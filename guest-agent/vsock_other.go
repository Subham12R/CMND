//go:build !linux

package main

import (
	"errors"
)

func runVsockServer(uint32, func(ioReadWriteCloser) error) error {
	return errors.New("AF_VSOCK guest agent is only supported on Linux")
}
