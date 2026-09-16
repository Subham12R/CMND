package main

import (
	"bytes"
	"context"
	"testing"
	"time"
)

func TestRejectsShellStringAndOversizedFrame(t *testing.T) {
	if _, err := decodeRequest([]byte(`{"version":1,"op":"exec","command":"echo hi"}`)); err == nil {
		t.Fatal("shell string accepted")
	}
	if _, err := decodeFrame(bytes.Repeat([]byte{'x'}, maxFrameBytes+1)); err == nil {
		t.Fatal("oversized frame accepted")
	}
}

func TestRunsAnExplicitArgvAndBoundsOutput(t *testing.T) {
	response, err := runGuestCommand(
		context.Background(),
		guestRequest{
			Version:        protocolVersion,
			ID:             "r1",
			Operation:      "exec",
			Argv:           []string{"/usr/bin/printf", "hello"},
			CWD:            "/tmp",
			TimeoutMS:      1000,
			MaxOutputBytes: 3,
		},
	)
	if err != nil {
		t.Fatal(err)
	}
	if response.ExitCode != 0 || response.Stdout != "hel" || !response.OutputTruncated {
		t.Fatalf("unexpected response: %+v", response)
	}
}

func TestReturnsNonZeroExitCode(t *testing.T) {
	response, err := runGuestCommand(
		context.Background(),
		guestRequest{
			Version:        protocolVersion,
			ID:             "r1",
			Operation:      "exec",
			Argv:           []string{"/bin/sh", "-c", "exit 7"},
			CWD:            "/tmp",
			TimeoutMS:      1000,
			MaxOutputBytes: 100,
		},
	)
	if err != nil {
		t.Fatal(err)
	}
	if response.ExitCode != 7 || response.Status != "failed" {
		t.Fatalf("unexpected response: %+v", response)
	}
}

func TestCommandContextHonorsTimeout(t *testing.T) {
	started := time.Now()
	response, err := runGuestCommand(
		context.Background(),
		guestRequest{
			Version:        protocolVersion,
			ID:             "r1",
			Operation:      "exec",
			Argv:           []string{"/bin/sleep", "1"},
			CWD:            "/tmp",
			TimeoutMS:      10,
			MaxOutputBytes: 100,
		},
	)
	if err != nil {
		t.Fatal(err)
	}
	if response.Status != "failed" || response.ExitCode == 0 {
		t.Fatalf("unexpected timeout response: %+v", response)
	}
	if time.Since(started) > time.Second {
		t.Fatal("timeout was not bounded")
	}
}
