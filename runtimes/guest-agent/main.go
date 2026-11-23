package main

import (
	"fmt"
	"os"
)

func main() {
	port, err := parseGuestPort(os.Args)
	if err != nil {
		fmt.Fprintln(os.Stderr, "odessus-guest:", err)
		os.Exit(64)
	}
	if err := runVsockServer(port, handleGuestConnection); err != nil {
		fmt.Fprintln(os.Stderr, "odessus-guest:", err)
		os.Exit(70)
	}
}
