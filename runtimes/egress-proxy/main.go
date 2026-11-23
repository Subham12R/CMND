package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"strconv"
	"strings"
	"time"
)

const (
	listenAddress        = ":8080"
	requestHeaderTimeout = 5 * time.Second
	dialTimeout          = 10 * time.Second
	tunnelTimeout        = 30 * time.Minute
	maxHeaderBytes       = 64 * 1024
)

type egressPolicy map[string]struct{}

func parseAllowlist(value string) (egressPolicy, error) {
	if strings.TrimSpace(value) == "" {
		return nil, errors.New("egress allowlist must not be empty")
	}

	policy := make(egressPolicy)
	for _, raw := range strings.Split(value, ",") {
		entry := strings.TrimSpace(raw)
		if entry == "" {
			return nil, errors.New("egress allowlist contains an empty destination")
		}
		host, port, err := splitDestination(entry)
		if err != nil {
			return nil, err
		}
		host, port, err = normalizeDestination(host, port)
		if err != nil {
			return nil, err
		}
		policy[net.JoinHostPort(host, port)] = struct{}{}
	}
	if len(policy) == 0 {
		return nil, errors.New("egress allowlist must not be empty")
	}
	return policy, nil
}

func splitDestination(value string) (string, string, error) {
	host, port, err := net.SplitHostPort(value)
	if err == nil {
		return host, port, nil
	}
	return "", "", fmt.Errorf("invalid egress destination %q", value)
}

func normalizeDestination(host, port string) (string, string, error) {
	if host == "" || port == "" || strings.ContainsAny(host, "*/") {
		return "", "", errors.New("egress destination must be an exact host:port")
	}
	if strings.ContainsAny(host, " \t\r\n") {
		return "", "", errors.New("egress destination must not contain whitespace")
	}

	portNumber, err := strconv.Atoi(port)
	if err != nil || portNumber < 1 || portNumber > 65535 {
		return "", "", fmt.Errorf("egress port is invalid: %q", port)
	}

	if ip := net.ParseIP(host); ip != nil {
		return ip.String(), strconv.Itoa(portNumber), nil
	}

	host = strings.TrimSuffix(strings.ToLower(host), ".")
	if !validHostname(host) {
		return "", "", fmt.Errorf("egress hostname is invalid: %q", host)
	}
	return host, strconv.Itoa(portNumber), nil
}

func validHostname(host string) bool {
	if len(host) == 0 || len(host) > 253 {
		return false
	}
	for _, label := range strings.Split(host, ".") {
		if len(label) == 0 || len(label) > 63 {
			return false
		}
		for index, character := range []byte(label) {
			alphanumeric := character >= 'a' && character <= 'z' ||
				character >= '0' && character <= '9'
			if !alphanumeric && character != '-' {
				return false
			}
			if (index == 0 || index == len(label)-1) && character == '-' {
				return false
			}
		}
	}
	return true
}

func (policy egressPolicy) allowed(host, port string) bool {
	host, port, err := normalizeDestination(host, port)
	if err != nil {
		return false
	}
	_, ok := policy[net.JoinHostPort(host, port)]
	return ok
}

var nonPublicPrefixes = []netip.Prefix{
	netip.MustParsePrefix("0.0.0.0/8"),
	netip.MustParsePrefix("10.0.0.0/8"),
	netip.MustParsePrefix("100.64.0.0/10"),
	netip.MustParsePrefix("127.0.0.0/8"),
	netip.MustParsePrefix("169.254.0.0/16"),
	netip.MustParsePrefix("172.16.0.0/12"),
	netip.MustParsePrefix("192.0.0.0/24"),
	netip.MustParsePrefix("192.0.2.0/24"),
	netip.MustParsePrefix("192.168.0.0/16"),
	netip.MustParsePrefix("198.18.0.0/15"),
	netip.MustParsePrefix("198.51.100.0/24"),
	netip.MustParsePrefix("203.0.113.0/24"),
	netip.MustParsePrefix("224.0.0.0/4"),
	netip.MustParsePrefix("240.0.0.0/4"),
	netip.MustParsePrefix("::/128"),
	netip.MustParsePrefix("::1/128"),
	netip.MustParsePrefix("fc00::/7"),
	netip.MustParsePrefix("fe80::/10"),
	netip.MustParsePrefix("ff00::/8"),
	netip.MustParsePrefix("2001:db8::/32"),
}

func isPublicDestination(ip net.IP) bool {
	if ip == nil {
		return false
	}
	address, err := netip.ParseAddr(ip.String())
	if err != nil {
		return false
	}
	address = address.Unmap()
	if !address.IsGlobalUnicast() {
		return false
	}
	for _, prefix := range nonPublicPrefixes {
		if prefix.Contains(address) {
			return false
		}
	}
	return true
}

func resolvePublicIPs(ctx context.Context, host string) []net.IP {
	if ip := net.ParseIP(host); ip != nil {
		if isPublicDestination(ip) {
			return []net.IP{ip}
		}
		return nil
	}

	ips, err := net.DefaultResolver.LookupIP(ctx, "ip", host)
	if err != nil {
		return nil
	}
	public := make([]net.IP, 0, len(ips))
	for _, ip := range ips {
		if isPublicDestination(ip) {
			public = append(public, ip)
		}
	}
	return public
}

func dialAllowed(ctx context.Context, host, port string) (net.Conn, error) {
	ips := resolvePublicIPs(ctx, host)
	if len(ips) == 0 {
		return nil, errors.New("destination did not resolve to a public address")
	}

	dialer := net.Dialer{Timeout: dialTimeout}
	var lastError error
	for _, ip := range ips {
		connection, err := dialer.DialContext(
			ctx,
			"tcp",
			net.JoinHostPort(ip.String(), port),
		)
		if err == nil {
			return connection, nil
		}
		lastError = err
	}
	return nil, fmt.Errorf("could not connect to allowed destination: %w", lastError)
}

type proxyHandler struct {
	policy egressPolicy
	dial   func(context.Context, string, string) (net.Conn, error)
}

func (handler proxyHandler) dialAllowed(ctx context.Context, host, port string) (net.Conn, error) {
	if handler.dial != nil {
		return handler.dial(ctx, host, port)
	}
	return dialAllowed(ctx, host, port)
}

func (handler proxyHandler) ServeHTTP(response http.ResponseWriter, request *http.Request) {
	host, port, err := requestDestination(request)
	if err != nil {
		http.Error(response, err.Error(), http.StatusBadRequest)
		return
	}
	if !handler.policy.allowed(host, port) {
		http.Error(response, "destination is not allowlisted", http.StatusForbidden)
		return
	}

	if request.Method == http.MethodConnect {
		handler.serveConnect(response, request, host, port)
		return
	}
	handler.serveHTTP(response, request)
}

func requestDestination(request *http.Request) (string, string, error) {
	if request.Method == http.MethodConnect {
		target := request.Host
		if target == "" && request.URL != nil {
			target = request.URL.Host
		}
		return splitDestination(target)
	}
	if request.URL == nil || request.URL.Host == "" {
		return "", "", errors.New("proxy requests require an absolute URL")
	}
	if request.URL.Scheme != "http" && request.URL.Scheme != "https" {
		return "", "", errors.New("proxy supports only HTTP and HTTPS")
	}

	host, port, err := splitDestinationWithDefault(
		request.URL.Host,
		"80",
	)
	if request.URL.Scheme == "https" {
		host, port, err = splitDestinationWithDefault(request.URL.Host, "443")
	}
	return host, port, err
}

func splitDestinationWithDefault(value, defaultPort string) (string, string, error) {
	host, port, err := net.SplitHostPort(value)
	if err == nil {
		return host, port, nil
	}
	if strings.Contains(value, ":") {
		return "", "", fmt.Errorf("invalid proxy destination %q", value)
	}
	return value, defaultPort, nil
}

func (handler proxyHandler) serveConnect(
	response http.ResponseWriter,
	request *http.Request,
	host string,
	port string,
) {
	upstream, err := handler.dialAllowed(request.Context(), host, port)
	if err != nil {
		http.Error(response, "allowed destination is unavailable", http.StatusBadGateway)
		return
	}

	hijacker, ok := response.(http.Hijacker)
	if !ok {
		upstream.Close()
		http.Error(response, "CONNECT is not supported", http.StatusInternalServerError)
		return
	}
	client, _, err := hijacker.Hijack()
	if err != nil {
		upstream.Close()
		http.Error(response, "CONNECT could not be established", http.StatusBadGateway)
		return
	}

	defer client.Close()
	defer upstream.Close()
	if _, err := io.WriteString(client, "HTTP/1.1 200 Connection Established\r\n\r\n"); err != nil {
		return
	}

	deadline := time.Now().Add(tunnelTimeout)
	_ = client.SetDeadline(deadline)
	_ = upstream.SetDeadline(deadline)
	finished := make(chan struct{}, 2)
	go copyConnection(upstream, client, finished)
	go copyConnection(client, upstream, finished)
	<-finished
}

func copyConnection(destination, source net.Conn, finished chan<- struct{}) {
	_, _ = io.Copy(destination, source)
	closeConnection(destination)
	closeConnection(source)
	finished <- struct{}{}
}

func closeConnection(connection net.Conn) {
	_ = connection.Close()
}

func (handler proxyHandler) serveHTTP(
	response http.ResponseWriter,
	request *http.Request,
) {
	transport := &http.Transport{
		Proxy: nil,
		DialContext: func(ctx context.Context, _, address string) (net.Conn, error) {
			targetHost, targetPort, err := net.SplitHostPort(address)
			if err != nil || !handler.policy.allowed(targetHost, targetPort) {
				return nil, errors.New("transport destination is not allowlisted")
			}
			return handler.dialAllowed(ctx, targetHost, targetPort)
		},
	}
	defer transport.CloseIdleConnections()

	request.Header.Del("Proxy-Connection")
	request.RequestURI = ""
	upstream, err := transport.RoundTrip(request)
	if err != nil {
		http.Error(response, "allowed destination is unavailable", http.StatusBadGateway)
		return
	}
	defer upstream.Body.Close()
	for key, values := range upstream.Header {
		response.Header()[key] = append([]string(nil), values...)
	}
	response.WriteHeader(upstream.StatusCode)
	_, _ = io.Copy(response, upstream.Body)
}

func main() {
	policy, err := parseAllowlist(os.Getenv("ODESSUS_EGRESS_ALLOWLIST"))
	if err != nil {
		log.Fatalf("invalid egress allowlist: %v", err)
	}

	server := &http.Server{
		Addr:              listenAddress,
		Handler:           proxyHandler{policy: policy},
		ReadHeaderTimeout: requestHeaderTimeout,
		MaxHeaderBytes:    maxHeaderBytes,
	}
	log.Fatal(server.ListenAndServe())
}
