// tlscheck verifies a fresh, CA- and SPKI-authenticated TLS handshake to the enclave.
package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

func clientConfig(host, pin string, groups []tls.CurveID) (*tls.Config, error) {
	digest, err := base64.StdEncoding.Strict().DecodeString(strings.TrimPrefix(pin, "sha256//"))
	if err != nil || len(digest) != sha256.Size || !strings.HasPrefix(pin, "sha256//") {
		return nil, errors.New("invalid SPKI SHA-256 pin")
	}
	var roots *x509.CertPool
	if caFile := strings.TrimSpace(os.Getenv("SSL_CERT_FILE")); caFile != "" {
		pemBytes, err := os.ReadFile(caFile)
		if err != nil {
			return nil, fmt.Errorf("read SSL_CERT_FILE: %w", err)
		}
		roots = x509.NewCertPool()
		if !roots.AppendCertsFromPEM(pemBytes) {
			return nil, errors.New("no valid certificates in SSL_CERT_FILE")
		}
	}
	return &tls.Config{
		ServerName:       host,
		RootCAs:          roots,
		MinVersion:       tls.VersionTLS13,
		MaxVersion:       tls.VersionTLS13,
		CurvePreferences: groups,
		VerifyConnection: func(state tls.ConnectionState) error {
			actual := sha256.Sum256(state.PeerCertificates[0].RawSubjectPublicKeyInfo)
			if !bytes.Equal(actual[:], digest) {
				return errors.New("enclave public-key pin mismatch")
			}
			return nil
		},
	}, nil
}

func isQuantumSafeCipher(suite uint16) bool {
	return suite == tls.TLS_AES_256_GCM_SHA384 || suite == tls.TLS_CHACHA20_POLY1305_SHA256
}

func handshake(conn net.Conn, cfg *tls.Config, expected tls.CurveID, require256 bool) (*tls.Conn, error) {
	peer := tls.Client(conn, cfg)
	if err := peer.Handshake(); err != nil {
		return nil, err
	}
	state := peer.ConnectionState()
	if state.DidResume || state.Version != tls.VersionTLS13 || state.CurveID != expected {
		return nil, fmt.Errorf("expected fresh TLS 1.3 with %v, negotiated %v", expected, state.CurveID)
	}
	if require256 && !isQuantumSafeCipher(state.CipherSuite) {
		return nil, fmt.Errorf("expected 256-bit TLS 1.3 cipher suite, negotiated %s", tls.CipherSuiteName(state.CipherSuite))
	}
	return peer, nil
}

func classicalRejected(err error) bool {
	var remote *net.OpError
	return errors.As(err, &remote) && remote.Op == "remote error" && remote.Err.Error() == "tls: handshake failure"
}

func check(endpoint *url.URL, pin, profile string, loopback bool) error {
	if endpoint.Scheme != "https" || endpoint.Hostname() == "" || endpoint.User != nil {
		return errors.New("health URL must be an HTTPS URL without credentials")
	}
	if profile != "compatibility" && profile != "strict" {
		return errors.New("unknown TLS profile")
	}
	port := endpoint.Port()
	if port == "" {
		port = "443"
	}
	host := endpoint.Hostname()
	if loopback {
		host = "127.0.0.1"
	}
	addr := net.JoinHostPort(host, port)
	for _, offer := range []string{"default", "hybrid", "classical"} {
		var groups []tls.CurveID
		expected := tls.X25519MLKEM768
		switch offer {
		case "hybrid":
			groups = []tls.CurveID{tls.X25519MLKEM768}
		case "classical":
			groups = []tls.CurveID{tls.X25519}
			expected = tls.X25519
		}
		cfg, err := clientConfig(endpoint.Hostname(), pin, groups)
		if err != nil {
			return err
		}
		require256 := profile == "strict" && offer != "classical"
		cipher, err := probe(addr, cfg, expected, endpoint, offer == "hybrid", require256)
		if profile == "strict" && offer == "classical" {
			// Only a peer's handshake_failure alert proves a protocol rejection.
			if !classicalRejected(err) {
				return fmt.Errorf("classical-only offer did not receive the required TLS rejection (%v)", err)
			}
			fmt.Println("classical offer: rejected")
			continue
		}
		if err != nil {
			return fmt.Errorf("%s offer: %w", offer, err)
		}
		fmt.Printf("%s offer: TLS 1.3 %v (0x%04x) %s\n", offer, expected, uint16(expected), tls.CipherSuiteName(cipher))
	}
	return nil
}

func probe(addr string, cfg *tls.Config, expected tls.CurveID, endpoint *url.URL, checkHealth, require256 bool) (uint16, error) {
	conn, err := net.DialTimeout("tcp", addr, 8*time.Second)
	if err != nil {
		return 0, err
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(12 * time.Second)); err != nil {
		return 0, err
	}
	peer, err := handshake(conn, cfg, expected, require256)
	if err != nil || !checkHealth {
		if err != nil {
			return 0, err
		}
		return peer.ConnectionState().CipherSuite, nil
	}
	req, err := http.NewRequestWithContext(context.Background(), http.MethodGet, endpoint.String(), nil)
	if err != nil {
		return 0, err
	}
	req.Close = true
	if err := req.Write(peer); err != nil {
		return 0, err
	}
	resp, err := http.ReadResponse(bufio.NewReader(peer), req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 0, fmt.Errorf("health returned HTTP %d", resp.StatusCode)
	}
	return peer.ConnectionState().CipherSuite, nil
}

func main() {
	target := flag.String("url", "", "HTTPS health endpoint")
	pin := flag.String("pin", "", "independently trusted sha256// SPKI pin")
	profile := flag.String("profile", "compatibility", "expected enclave profile (compatibility or strict)")
	loopback := flag.Bool("loopback", false, "connect to local ingress with the URL host as TLS identity")
	flag.Parse()
	endpoint, err := url.Parse(*target)
	if err == nil {
		err = check(endpoint, *pin, *profile, *loopback)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
