package main

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strconv"
	"time"
)

type ioReadWriteCloser interface {
	io.Reader
	io.Writer
	io.Closer
}

func newBoundedScanner(reader io.Reader) *bufio.Scanner {
	scanner := bufio.NewScanner(reader)
	scanner.Buffer(make([]byte, 4096), maxFrameBytes)
	return scanner
}

type limitedBuffer struct {
	buffer    bytes.Buffer
	limit     int
	truncated bool
}

func (buffer *limitedBuffer) Write(data []byte) (int, error) {
	remaining := buffer.limit - buffer.buffer.Len()
	if remaining > 0 {
		count := len(data)
		if count > remaining {
			count = remaining
		}
		_, _ = buffer.buffer.Write(data[:count])
	}
	if len(data) > remaining {
		buffer.truncated = true
	}
	return len(data), nil
}

func (buffer *limitedBuffer) String() string {
	return buffer.buffer.String()
}

func runGuestCommand(parent context.Context, request guestRequest) (guestResponse, error) {
	if err := validateRequest(request); err != nil {
		return guestResponse{}, err
	}
	if request.Operation != "exec" {
		return guestResponse{}, errors.New("only exec requests can run commands")
	}

	contextWithTimeout, cancel := context.WithTimeout(
		parent,
		time.Duration(request.TimeoutMS)*time.Millisecond,
	)
	defer cancel()

	command := exec.CommandContext(
		contextWithTimeout,
		request.Argv[0],
		request.Argv[1:]...,
	)
	command.Dir = request.CWD
	stdout := &limitedBuffer{limit: request.MaxOutputBytes}
	stderr := &limitedBuffer{limit: request.MaxOutputBytes}
	command.Stdout = stdout
	command.Stderr = stderr

	runError := command.Run()
	exitCode := 0
	status := "succeeded"
	errorText := ""
	if runError != nil {
		status = "failed"
		exitCode = -1
		var exitError *exec.ExitError
		if errors.As(runError, &exitError) {
			exitCode = exitError.ExitCode()
		}
		if errors.Is(contextWithTimeout.Err(), context.DeadlineExceeded) {
			errorText = "guest command timed out"
		} else {
			errorText = runError.Error()
		}
	}

	response := guestResponse{
		ID:              request.ID,
		Status:          status,
		ExitCode:        exitCode,
		Stdout:          stdout.String(),
		Stderr:          stderr.String(),
		OutputTruncated: stdout.truncated || stderr.truncated,
		Error:           errorText,
	}
	response = fitResponse(response)
	return response, nil
}

func fitResponse(response guestResponse) guestResponse {
	for {
		data, err := encodeResponse(response)
		if err == nil && len(data) <= maxFrameBytes {
			return response
		}
		if len(response.Stdout) >= len(response.Stderr) && response.Stdout != "" {
			response.Stdout = trimUTF8(response.Stdout)
		} else if response.Stderr != "" {
			response.Stderr = trimUTF8(response.Stderr)
		} else {
			response.Error = "guest response exceeded maximum size"
			response.OutputTruncated = true
			return response
		}
		response.OutputTruncated = true
	}
}

func trimUTF8(value string) string {
	if len(value) <= 1024 {
		return ""
	}
	value = value[:len(value)-1024]
	for len(value) > 0 && (value[len(value)-1]&0xc0) == 0x80 {
		value = value[:len(value)-1]
	}
	return value
}

func handleGuestConnection(connection ioReadWriteCloser) error {
	scanner := newBoundedScanner(connection)
	for scanner.Scan() {
		request, err := decodeRequest(scanner.Bytes())
		if err != nil {
			return writeGuestResponse(connection, guestResponse{
				ID:     "unknown",
				Status: "failed",
				Error:  err.Error(),
			})
		}
		switch request.Operation {
		case "ready":
			if err := writeGuestResponse(connection, guestResponse{
				ID:     request.ID,
				Status: "ready",
			}); err != nil {
				return err
			}
		case "exec":
			response, err := runGuestCommand(context.Background(), request)
			if err != nil {
				return writeGuestResponse(connection, guestResponse{
					ID:     request.ID,
					Status: "failed",
					Error:  err.Error(),
				})
			}
			if err := writeGuestResponse(connection, response); err != nil {
				return err
			}
		case "shutdown":
			return writeGuestResponse(connection, guestResponse{
				ID:     request.ID,
				Status: "shutdown",
			})
		}
	}
	if err := scanner.Err(); err != nil {
		return err
	}
	return nil
}

func writeGuestResponse(connection ioReadWriteCloser, response guestResponse) error {
	data, err := encodeResponse(response)
	if err != nil {
		return err
	}
	_, err = connection.Write(data)
	return err
}

func parseGuestPort(arguments []string) (uint32, error) {
	port := uint64(1024)
	for index := 1; index < len(arguments); index++ {
		if arguments[index] != "--port" {
			return 0, fmt.Errorf("unknown guest-agent option: %s", arguments[index])
		}
		if index+1 >= len(arguments) {
			return 0, errors.New("missing value for --port")
		}
		value, err := parseUint(arguments[index+1])
		if err != nil || value < 1 || value > 65535 {
			return 0, errors.New("guest-agent port must be between 1 and 65535")
		}
		port = value
		index++
	}
	return uint32(port), nil
}

func parseUint(value string) (uint64, error) {
	if value == "" {
		return 0, errors.New("empty integer")
	}
	result, err := strconv.ParseUint(value, 10, 64)
	if err != nil {
		return 0, errors.New("invalid integer")
	}
	return result, nil
}
