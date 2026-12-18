package main

import (
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/pem"
	"errors"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// Each production SSL context needs a fresh process. OpenSSL loads its policy at initialization.
const pythonPeer = `
import socket, ssl, sys
from scripts.nitro.gunicorn_tls import ssl_context
cert, key = sys.argv[1:]
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(cert, key)
configured = ssl_context(None, lambda: ctx)
with socket.socket(fileno=3) as conn:
    try:
        with configured.wrap_socket(conn, server_side=True) as peer:
            if peer.recv(1) == b"!":
                peer.sendall(b"!")
    except ssl.SSLError:
        pass
`

func TestEnclaveHandshake(t *testing.T) {
	root, err := filepath.Abs("../..")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	cert, key := filepath.Join(dir, "test.crt"), filepath.Join(dir, "test.key")
	output, err := exec.Command("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", key, "-out", cert).CombinedOutput()
	if err != nil {
		t.Fatalf("test certificate: %s (%v)", output, err)
	}
	data, err := os.ReadFile(cert)
	if err != nil {
		t.Fatal(err)
	}
	block, _ := pem.Decode(data)
	leaf, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256(leaf.RawSubjectPublicKeyInfo)
	pin := "sha256//" + base64.StdEncoding.EncodeToString(digest[:])
	roots := x509.NewCertPool()
	roots.AddCert(leaf)
	for _, tc := range []struct {
		name, profile   string
		group, expected tls.CurveID
		failure         string
	}{
		{"preferred", "compatibility", 0, tls.X25519MLKEM768, ""},
		{"forced_hybrid", "compatibility", tls.X25519MLKEM768, tls.X25519MLKEM768, ""},
		{"fallback", "compatibility", tls.X25519, tls.X25519, ""},
		{"legacy_tls12", "compatibility", 0, tls.X25519, ""},
		{"required_hybrid", "strict", tls.X25519MLKEM768, tls.X25519MLKEM768, ""},
		{"classical_rejected", "strict", tls.X25519, 0, "handshake"},
		{"tls12_rejected", "strict", tls.X25519, 0, "version"},
		{"wrong_hostname", "strict", tls.X25519MLKEM768, 0, "hostname"},
		{"wrong_root", "strict", tls.X25519MLKEM768, 0, "root"},
		{"wrong_pin", "strict", tls.X25519MLKEM768, 0, "pin"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
			if err != nil {
				t.Fatal(err)
			}
			parent := os.NewFile(uintptr(fds[0]), "client")
			child := os.NewFile(uintptr(fds[1]), "server")
			defer child.Close()
			conn, err := net.FileConn(parent)
			parent.Close()
			if err != nil {
				t.Fatal(err)
			}
			defer conn.Close()
			python := os.Getenv("TEST_PYTHON")
			if python == "" {
				python = "python3"
			}
			cmd := exec.Command(python, "-c", pythonPeer, cert, key)
			cmd.Dir = root
			cmd.ExtraFiles = []*os.File{child}
			cmd.Env = append(os.Environ(), "NITRO_TLS_PROFILE="+tc.profile,
				"OPENSSL_CONF="+filepath.Join(root, "deployment/nitro/tls", tc.profile+".cnf"))
			cmd.Stderr = os.Stderr
			if err := cmd.Start(); err != nil {
				t.Fatal(err)
			}
			child.Close()
			defer func() {
				conn.Close()
				if err := cmd.Wait(); err != nil {
					t.Errorf("Python TLS peer: %v", err)
				}
			}()
			var groups []tls.CurveID
			if tc.group != 0 {
				groups = []tls.CurveID{tc.group}
			}
			cfg, err := clientConfig("localhost", pin, groups)
			if err != nil {
				t.Fatal(err)
			}
			cfg.RootCAs = roots
			cfg.ClientSessionCache = tls.NewLRUClientSessionCache(1)
			switch tc.failure {
			case "hostname":
				cfg.ServerName = "wrong.test"
			case "root":
				cfg.RootCAs = x509.NewCertPool()
			case "pin":
				cfg, _ = clientConfig("localhost", "sha256//"+base64.StdEncoding.EncodeToString(make([]byte, 32)), groups)
				cfg.RootCAs = roots
			}
			conn.SetDeadline(time.Now().Add(5 * time.Second))
			var peer *tls.Conn
			if tc.name == "legacy_tls12" || tc.failure == "version" {
				cfg.MinVersion = tls.VersionTLS12
				cfg.MaxVersion = tls.VersionTLS12
				peer = tls.Client(conn, cfg)
				err = peer.Handshake()
			} else {
				peer, err = handshake(conn, cfg, tc.expected, tc.profile == "strict")
			}
			switch tc.failure {
			case "":
				if err != nil {
					t.Fatal(err)
				}
				if _, err := peer.Write([]byte("!")); err != nil {
					t.Fatal(err)
				}
				var ack [1]byte
				if _, err := peer.Read(ack[:]); err != nil || ack[0] != '!' {
					t.Fatalf("TLS application round trip: %v", err)
				}
				if tc.name == "preferred" || tc.name == "required_hybrid" {
					_, hasTicket := cfg.ClientSessionCache.Get("localhost")
					if hasTicket != (tc.profile == "compatibility") {
						t.Fatalf("unexpected TLS 1.3 ticket availability: %v", hasTicket)
					}
				}
			case "handshake":
				if !classicalRejected(err) {
					t.Fatalf("expected handshake alert, got %v", err)
				}
			case "version":
				if err == nil || !strings.Contains(err.Error(), "protocol version") {
					t.Fatalf("expected protocol version alert, got %v", err)
				}
			case "hostname":
				var mismatch x509.HostnameError
				if !errors.As(err, &mismatch) {
					t.Fatalf("expected hostname rejection, got %v", err)
				}
			case "root":
				var unknown x509.UnknownAuthorityError
				if !errors.As(err, &unknown) {
					t.Fatalf("expected trust rejection, got %v", err)
				}
			case "pin":
				if err == nil || err.Error() != "enclave public-key pin mismatch" {
					t.Fatalf("expected pin rejection, got %v", err)
				}
			}
		})
	}
}
