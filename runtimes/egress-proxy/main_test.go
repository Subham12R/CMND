package main

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestAllowlistRequiresExactHostAndPort(t *testing.T) {
	policy, err := parseAllowlist("API.Example.com:443")
	if err != nil {
		t.Fatal(err)
	}
	if !policy.allowed("api.example.com", "443") {
		t.Fatal("expected exact destination")
	}
	if policy.allowed("api.example.com", "80") {
		t.Fatal("unexpected port match")
	}
	if policy.allowed("other.example.com", "443") {
		t.Fatal("unexpected host match")
	}
}

func TestParseAllowlistRejectsWildcardsAndSchemes(t *testing.T) {
	for _, value := range []string{
		"*.example.com:443",
		"https://example.com:443",
		"example.com",
		"example.com:0",
	} {
		t.Run(value, func(t *testing.T) {
			if _, err := parseAllowlist(value); err == nil {
				t.Fatal("expected invalid allowlist")
			}
		})
	}
}

func TestPrivateResolvedAddressesAreRejected(t *testing.T) {
	for _, value := range []string{
		"127.0.0.1",
		"10.0.0.1",
		"192.168.1.1",
		"169.254.1.1",
		"::1",
	} {
		t.Run(value, func(t *testing.T) {
			if isPublicDestination(net.ParseIP(value)) {
				t.Fatal("private address accepted")
			}
		})
	}
}

func TestProxyForwardsAllowedHTTPThroughCheckedDial(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		_, _ = io.WriteString(response, "allowed")
	}))
	defer upstream.Close()
	upstreamAddress := strings.TrimPrefix(upstream.URL, "http://")

	policy, err := parseAllowlist("api.example.com:80")
	if err != nil {
		t.Fatal(err)
	}
	recorder := httptest.NewRecorder()
	request := httptest.NewRequest(http.MethodGet, "http://api.example.com/", nil)
	proxy := proxyHandler{
		policy: policy,
		dial: func(context.Context, string, string) (net.Conn, error) {
			return net.Dial("tcp", upstreamAddress)
		},
	}

	proxy.ServeHTTP(recorder, request)

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, want %d", recorder.Code, http.StatusOK)
	}
	if recorder.Body.String() != "allowed" {
		t.Fatalf("body = %q, want %q", recorder.Body.String(), "allowed")
	}
}

func TestProxyRejectsUnlistedConnectBeforeDial(t *testing.T) {
	policy, err := parseAllowlist("api.example.com:443")
	if err != nil {
		t.Fatal(err)
	}
	request := httptest.NewRequest(http.MethodConnect, "https://other.example.com:443", nil)
	recorder := httptest.NewRecorder()

	proxyHandler{policy: policy}.ServeHTTP(recorder, request)

	if recorder.Code != http.StatusForbidden {
		t.Fatalf("status = %d, want %d", recorder.Code, http.StatusForbidden)
	}
}
