### 🛡️  TEE‑Proxy / Network Hardening Playbook

#### 0.  Base image
*Use Enclaive SGX‑Nginx or Nitro vsock proxy skeleton.*  

#### 1.  HTTP scrubber (nginx.conf)
```nginx
proxy_set_header Cookie "";
proxy_set_header User-Agent "Mozilla/5.0 (TEEProxy)";
proxy_hide_header Set-Cookie;
proxy_set_header Accept-Language "";
proxy_hide_header Alt-Svc;   # blocks QUIC upgrade
add_header Clear-Site-Data "*" always;
```

#### 2.  Encrypt / randomise every handshake
| Step | Command / Repo | Why |
|------|----------------|-----|
| **ECH** | Build OpenSSL ≥3.2 with `--enable-ech` | Hide SNI |
| **uTLS** | `go get github.com/refraction-networking/utls` | Randomise JA3 |
| **ODoH** | Run Cloudflare odoh relay & target inside enclave | Split DNS from IP |

#### 3.  Disable or pad QUIC / HTTP‑3
```bash
iptables -A OUTPUT -p udp --dport 443 -j DROP
# or
masque_proxy --padding=1024
```

#### 4.  Traffic shaper
```bash
tc qdisc add dev eth0 root tbf rate 64kbit burst 15k latency 400ms
```

#### 5.  Entry‑node WireGuard

* SNI encrypted ✔
* JA3 common ✔
* DNS only ODoH relay ✔
* QUIC blocked/padded ✔
* Burst pattern flat ✔ 