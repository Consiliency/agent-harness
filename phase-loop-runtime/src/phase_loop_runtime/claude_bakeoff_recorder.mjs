// The W0 capture twin's request recorder (SEATS CLAUDE lane D, IF-0-CLAUDE-2).
//
// It runs on the host, for one capture twin, on the verified srt install the seat egress
// layer uses; seat_egress/ is not edited. srt terminates TLS with a per-window private CA
// (trusted only through the twin's CA variable) and calls a filter for every request that it
// accepts, which this recorder allows and records as METHOD, HOST and a TEMPLATED PATH: never
// a header, a query, a body or an untemplated identifier. The front hands srt only a positively parsed
// TLS ClientHello whose SNI names the CONNECT target, so every recorded connection is one
// srt terminated; any other first flight is closed and recorded as not terminated. Every
// accepted connection is recorded exactly once, when it closes or when the recorder stops.
// The front calls srt's own terminator (tls-terminate-proxy.js, part of the hash-pinned
// install) once per connection, with a filter made for that connection. So each request is
// tied to the CONNECT and TLS session it came on, however many connections to one host are
// open. A request that comes without such a connection to its host is written as
// unattributed. A set is complete only when every connection was terminated and carried a
// request of its own. Only traffic sent through this proxy is recorded.
//
// Not seen: what srt refuses before it calls the filter, which is an upgrade, a malformed
// request, TRACE, an unknown Expect and a request cut off in its header. None of these reaches
// a provider. On a connection of its own such a request leaves the set incomplete. On a
// connection that also carried a normal request it leaves no trace, and the set can be complete.
//
// argv: <srt dist/index.js> <config.json>. config: {ca_cert, ca_key, out}. One JSON line on
// stdout when ready: {"port": N, "token": "..."} (the token goes only into the twin's proxy
// variable). It exits when stdin closes. Output lines (appended to config.out, mode 0600):
//   {"kind":"request","method":..., "host":..., "path_template":...}
//   {"kind":"unattributed"}
//   {"kind":"connection","terminated":bool,"parsed":bool}
//   {"kind":"summary","accepted":N,"recorded":N}   (last, at shutdown)
import { appendFileSync, readFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { pathToFileURL } from 'node:url';

const srt = pathToFileURL(process.argv[2]);
const { SandboxManager } = await import(srt);
const { terminateAndForward } = await import(new URL('sandbox/tls-terminate-proxy.js', srt));
const { createResolvedAddressGuard } = await import(new URL('sandbox/resolved-address-guard.js', srt));
const config = JSON.parse(readFileSync(process.argv[3], 'utf8'));

const IDENTIFIER = /^(?:[0-9a-f]{8}-[0-9a-f-]{27,}|[0-9]{4,}|[0-9a-f]{12,}|[A-Za-z0-9_-]{24,}|.*[0-9].*[0-9].*[0-9].*|.*\..*)$/i;
const LITERAL = /^(?:[a-z][a-z0-9._-]{0,63}|v[0-9]{1,3})$/;
// Collections whose next segment names one member: always {id}, however word-like.
const ID_PARENTS = new Set(['organizations', 'orgs', 'users', 'accounts', 'projects', 'workspaces',
  'members', 'sessions', 'conversations', 'teams', 'customers', 'keys', 'api_keys', 'files',
  'threads']);

function template(pathname) {
  let previous = '';
  const segments = pathname.split('/').slice(1).map(segment => {
    const parent = previous;
    previous = '{id}';
    if (segment === '') { previous = ''; return ''; }
    let decoded = segment;
    try { decoded = decodeURIComponent(segment); } catch { return '{id}'; }
    if (ID_PARENTS.has(parent) || IDENTIFIER.test(decoded) || !LITERAL.test(decoded)) return '{id}';
    previous = decoded;
    return decoded;
  });
  return '/' + segments.join('/');
}

function record(line) {
  appendFileSync(config.out, JSON.stringify(line) + '\n', { mode: 0o600 });
}

// Every accepted connection's state, while it is open.
const open = new Set();
let accepted = 0;
let recorded = 0;

// The filter of one connection. `state` is that connection's, or null for srt's own proxy,
// which nothing here uses.
function recordFor(state) {
  return async request => {
    let url;
    try { url = new URL(request.url); } catch { record({ kind: 'unattributed' }); return { action: 'allow' }; }
    const host = url.hostname.toLowerCase();
    if (state && state.target === host) state.requests += 1;
    else record({ kind: 'unattributed' });
    record({ kind: 'request', method: String(request.method).toUpperCase(), host,
             path_template: template(url.pathname) });
    return { action: 'allow' };
  };
}

const domains = { allowedDomains: ['*'], deniedDomains: [] };
await SandboxManager.initialize({
  network: {
    ...domains,
    tlsTerminate: { caCertPath: config.ca_cert, caKeyPath: config.ca_key },
    filterRequest: recordFor(null),
  },
  filesystem: { denyRead: [], allowWrite: [], denyWrite: [] },
});
const ca = SandboxManager.getMitmCA();
const token = SandboxManager.getProxyAuthToken();
if (!ca || !token) {
  process.stderr.write('tls termination is not active\n');
  process.exit(3);
}
// The same address check that srt's own proxy makes before it dials a host.
const guard = createResolvedAddressGuard(domains);
const expectedAuth = 'Basic ' + Buffer.from(`srt:${token}`, 'utf8').toString('base64');
const MAX_HEADER = 16 * 1024;
const MAX_FIRST_RECORD = 18 * 1024;

function clientHelloSNI(buf) {
  if (buf.length < 5) return 'need-more';
  if (buf[0] !== 0x16 || buf[1] !== 0x03 || buf[2] > 0x03) return null;
  const recLen = (buf[3] << 8) | buf[4];
  if (recLen < 4 || recLen > MAX_FIRST_RECORD) return null;
  if (buf.length < 5 + recLen) return 'need-more';
  let p = 5;
  if (buf[p] !== 0x01) return null;
  const hsEnd = p + 4 + ((buf[p + 1] << 16) | (buf[p + 2] << 8) | buf[p + 3]);
  if (hsEnd > 5 + recLen) return null;
  p += 4 + 2 + 32;
  if (p + 1 > hsEnd) return null;
  p += 1 + buf[p];
  if (p + 2 > hsEnd) return null;
  p += 2 + ((buf[p] << 8) | buf[p + 1]);
  if (p + 1 > hsEnd) return null;
  p += 1 + buf[p];
  if (p + 2 > hsEnd) return null;
  let extEnd = p + 2 + ((buf[p] << 8) | buf[p + 1]);
  p += 2;
  if (extEnd > hsEnd) extEnd = hsEnd;
  while (p + 4 <= extEnd) {
    const type = (buf[p] << 8) | buf[p + 1];
    const len = (buf[p + 2] << 8) | buf[p + 3];
    p += 4;
    if (p + len > extEnd) return null;
    if (type === 0x0000) {
      let q = p + 2;
      while (q + 3 <= p + len) {
        const nameLen = (buf[q + 1] << 8) | buf[q + 2];
        if (buf[q] === 0x00) return buf.slice(q + 3, q + 3 + nameLen).toString('ascii').toLowerCase();
        q += 3 + nameLen;
      }
      return null;
    }
    p += len;
  }
  return null;
}

function connection(state) {
  if (state.recorded) return;
  state.recorded = true;
  open.delete(state);
  recorded += 1;
  const parsed = state.terminated && state.requests > 0;
  record({ kind: 'connection', terminated: state.terminated, parsed });
}

const front = createServer(client => {
  accepted += 1;
  const state = { target: null, terminated: false, requests: 0, recorded: false };
  open.add(state);
  client.on('error', () => client.destroy());
  client.once('close', () => connection(state));
  let buf = Buffer.alloc(0);
  let phase = 'connect';
  const onData = chunk => {
    buf = Buffer.concat([buf, chunk]);
    if (phase === 'connect') {
      const idx = buf.indexOf('\r\n\r\n');
      if (idx === -1) { if (buf.length > MAX_HEADER) client.destroy(); return; }
      const header = buf.slice(0, idx).toString('latin1');
      buf = buf.slice(idx + 4);
      const auth = /\r\nproxy-authorization:[ \t]*([^\r\n]+)/i.exec('\r\n' + header);
      const m = /^CONNECT[ \t]+([^\s:]+):(\d+)[ \t]/i.exec(header.split('\r\n')[0]);
      if (!auth || auth[1].trim() !== expectedAuth || !m) { client.destroy(); return; }
      state.target = m[1].toLowerCase();
      state.port = Number(m[2]);
      if (state.port < 1 || state.port > 65535) { client.destroy(); return; }
      phase = 'firstflight';
      client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      if (buf.length === 0) return;
    }
    const sni = clientHelloSNI(buf);
    if (sni === 'need-more') { if (buf.length > MAX_FIRST_RECORD) client.destroy(); return; }
    if (sni !== state.target) { client.destroy(); return; }
    // Paused, so that no byte is lost until srt reads the socket itself.
    client.removeListener('data', onData);
    client.pause();
    state.terminated = true;
    terminateAndForward(ca, recordFor(state), undefined, undefined, client, buf,
                        { hostname: state.target, port: state.port, lookup: guard.lookupFor(state.port) });
  };
  client.on('data', onData);
});
front.on('error', err => { process.stderr.write(`front: ${err.message}\n`); process.exit(3); });
front.listen(0, '127.0.0.1', () => {
  process.stdout.write(JSON.stringify({ port: front.address().port, token }) + '\n');
});
process.stdin.resume();
process.stdin.on('end', async () => {
  try { front.close(); } catch { /* closing */ }
  // Let connections the client already closed finish closing here (bounded); one still open
  // after that was never seen to finish: never parsed.
  const deadline = Date.now() + 5000;
  while (open.size && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 50));
  for (const state of [...open]) { state.requests = 0; connection(state); }
  record({ kind: 'summary', accepted, recorded });
  await SandboxManager.reset();
  process.exit(0);
});
