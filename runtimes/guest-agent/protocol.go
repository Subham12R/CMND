package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
)

const (
	protocolVersion  = 1
	maxFrameBytes    = 64 * 1024
	maxOutputBytes   = 100_000
	maxArgumentBytes = 4096
)

type guestRequest struct {
	Version        int      `json:"version"`
	ID             string   `json:"id"`
	Operation      string   `json:"op"`
	Argv           []string `json:"argv,omitempty"`
	CWD            string   `json:"cwd,omitempty"`
	TimeoutMS      int      `json:"timeout_ms,omitempty"`
	MaxOutputBytes int      `json:"max_output_bytes,omitempty"`
}

type guestResponse struct {
	Version         int    `json:"version"`
	ID              string `json:"id"`
	Status          string `json:"status"`
	ExitCode        int    `json:"exit_code"`
	Stdout          string `json:"stdout,omitempty"`
	Stderr          string `json:"stderr,omitempty"`
	OutputTruncated bool   `json:"output_truncated"`
	Error           string `json:"error,omitempty"`
}

func decodeFrame(frame []byte) ([]byte, error) {
	if len(frame)+1 > maxFrameBytes {
		return nil, errors.New("control frame exceeds maximum size")
	}
	frame = bytes.TrimSuffix(frame, []byte{'\n'})
	if len(frame) == 0 {
		return nil, errors.New("control frame is empty")
	}
	return frame, nil
}

func decodeRequest(frame []byte) (guestRequest, error) {
	data, err := decodeFrame(frame)
	if err != nil {
		return guestRequest{}, err
	}

	var request guestRequest
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&request); err != nil {
		return guestRequest{}, fmt.Errorf("decode request: %w", err)
	}
	var extra any
	if err := decoder.Decode(&extra); !errors.Is(err, io.EOF) {
		if err == nil {
			return guestRequest{}, errors.New("control frame contains multiple JSON values")
		}
		return guestRequest{}, fmt.Errorf("decode trailing request data: %w", err)
	}
	if err := validateRequest(request); err != nil {
		return guestRequest{}, err
	}
	return request, nil
}

func validateRequest(request guestRequest) error {
	if request.Version != protocolVersion {
		return errors.New("unsupported control protocol version")
	}
	if request.ID == "" || len([]byte(request.ID)) > 128 {
		return errors.New("request id must contain 1 to 128 bytes")
	}
	switch request.Operation {
	case "ready", "shutdown":
		if len(request.Argv) != 0 || request.CWD != "" || request.TimeoutMS != 0 || request.MaxOutputBytes != 0 {
			return fmt.Errorf("%s does not accept execution fields", request.Operation)
		}
	case "exec":
		if len(request.Argv) == 0 {
			return errors.New("argv must not be empty")
		}
		for _, argument := range request.Argv {
			if argument == "" || len([]byte(argument)) > maxArgumentBytes {
				return errors.New("argv entries must contain 1 to 4096 bytes")
			}
		}
		if request.CWD == "" || request.CWD[0] != '/' {
			return errors.New("cwd must be an absolute path")
		}
		if request.TimeoutMS < 1 || request.TimeoutMS > 120_000 {
			return errors.New("timeout_ms must be between 1 and 120000")
		}
		if request.MaxOutputBytes < 1 || request.MaxOutputBytes > maxOutputBytes {
			return errors.New("max_output_bytes must be between 1 and 100000")
		}
	default:
		return fmt.Errorf("unsupported operation: %s", request.Operation)
	}
	return nil
}

func encodeResponse(response guestResponse) ([]byte, error) {
	response.Version = protocolVersion
	data, err := json.Marshal(response)
	if err != nil {
		return nil, fmt.Errorf("encode response: %w", err)
	}
	if len(data)+1 > maxFrameBytes {
		return nil, errors.New("control response exceeds maximum size")
	}
	return append(data, '\n'), nil
}
