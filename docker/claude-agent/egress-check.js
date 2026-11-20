// Egress proof through the container's configured HTTPS_PROXY, the same path a
// proxy-aware client (Claude Code) uses. The provider tunnels and answers over
// TLS; every other destination is refused by the allowlisting proxy. A direct
// connection (no proxy) must fail: the task network is internal-only.
const http = require("http");
const tls = require("tls");
const proxy = new URL(process.env.HTTPS_PROXY);

function viaProxy(host) {
  return new Promise((resolve) => {
    const request = http.request({ host: proxy.hostname, port: proxy.port, method: "CONNECT", path: `${host}:443`, timeout: 8000 });
    request.on("connect", (response, socket) => {
      if (response.statusCode !== 200) { socket.destroy(); return resolve(`REFUSED  ${host} (proxy said ${response.statusCode})`); }
      const secure = tls.connect({ socket, servername: host }, () => {
        secure.write(`GET / HTTP/1.1\r\nHost: ${host}\r\nConnection: close\r\n\r\n`);
      });
      secure.once("data", (chunk) => { resolve(`REACHED  ${host} (${chunk.toString().split("\r\n")[0]}, TLS cert ${secure.getPeerCertificate().subject?.CN})`); secure.destroy(); });
      secure.on("error", (error) => resolve(`FAILED   ${host} (${error.code})`));
    });
    request.on("timeout", () => { request.destroy(); resolve(`TIMEOUT  ${host}`); });
    request.on("error", (error) => resolve(`FAILED   ${host} (${error.code})`));
    request.end();
  });
}

function direct(host) {
  return new Promise((resolve) => {
    const socket = tls.connect({ host, port: 443, servername: host, timeout: 5000 }, () => { resolve(`DIRECT REACHED ${host} (BAD)`); socket.destroy(); });
    socket.on("error", (error) => resolve(`DIRECT BLOCKED ${host} (${error.code})`));
    socket.on("timeout", () => { socket.destroy(); resolve(`DIRECT BLOCKED ${host} (timeout)`); });
  });
}

(async () => {
  for (const host of ["api.anthropic.com", "example.com", "registry.npmjs.org", "github.com"]) console.log(await viaProxy(host));
  console.log(await direct("api.anthropic.com"));
})();
