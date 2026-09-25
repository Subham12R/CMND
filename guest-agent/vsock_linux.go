//go:build linux

package main

import (
	"fmt"
	"os"
	"syscall"
	"unsafe"
)

const vmaddrCIDAny = 0xffffffff

type sockaddrVM struct {
	family   uint16
	reserved uint16
	port     uint32
	cid      uint32
	zero     [4]byte
}

func runVsockServer(port uint32, handler func(ioReadWriteCloser) error) error {
	fmt.Fprintf(os.Stderr, "odessus-guest: opening AF_VSOCK port %d\n", port)
	fileDescriptor, err := syscall.Socket(syscall.AF_VSOCK, syscall.SOCK_STREAM, 0)
	if err != nil {
		return fmt.Errorf("create AF_VSOCK socket: %w", err)
	}
	defer syscall.Close(fileDescriptor)

	address := sockaddrVM{
		family: syscall.AF_VSOCK,
		port:   port,
		cid:    vmaddrCIDAny,
	}
	_, _, bindErrno := syscall.Syscall6(
		syscall.SYS_BIND,
		uintptr(fileDescriptor),
		uintptr(unsafe.Pointer(&address)),
		unsafe.Sizeof(address),
		0,
		0,
		0,
	)
	if bindErrno != 0 {
		return fmt.Errorf("bind AF_VSOCK socket: %w", bindErrno)
	}
	if err := syscall.Listen(fileDescriptor, 1); err != nil {
		return fmt.Errorf("listen on AF_VSOCK socket: %w", err)
	}
	fmt.Fprintln(os.Stderr, "odessus-guest: listening on AF_VSOCK")

	for {
		clientDescriptor, _, acceptErrno := syscall.Syscall(
			syscall.SYS_ACCEPT,
			uintptr(fileDescriptor),
			0,
			0,
		)
		if acceptErrno != 0 {
			return fmt.Errorf("accept AF_VSOCK connection: %w", acceptErrno)
		}
		connection := os.NewFile(clientDescriptor, "odessus-guest-vsock")
		if connection == nil {
			_ = syscall.Close(int(clientDescriptor))
			return fmt.Errorf("create guest connection")
		}
		handlerError := handler(connection)
		_ = connection.Close()
		if handlerError != nil {
			return handlerError
		}
	}
}
