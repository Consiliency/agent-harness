// Caller and guest entry points for the pinned agent-toolkit channel relay.
import { spawn } from "node:child_process";
import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { mkdir, readFile, unlink, writeFile } from "node:fs/promises";
import { request as httpsRequest } from "node:https";
import { createConnection, createServer } from "node:net";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const ROUTES = Object.freeze({
    openai: ["openai-codex", "openai"],
    xai: ["xai"],
});
const ENDPOINTS = Object.freeze({
    "openai-codex": { origin: "https://chatgpt.com", path: "/backend-api", inference: ["/backend-api/codex/responses"] },
    openai: { origin: "https://api.openai.com", path: "/v1", inference: ["/v1/responses"] },
    xai: { origin: "https://api.x.ai", path: "/v1", inference: ["/v1/responses", "/v1/chat/completions"] },
});
const CODEX_ACCOUNT_CLAIM = "https://api.openai.com/auth";
const KEY_BYTES = 32;
const GUEST_HANDSHAKE_MS = 1000;
const FAILURE_CATEGORIES = new Set(["auth", "route", "link", "exit", "refused", "quota"]);
const QUOTA_PREFIX_BYTES = 8192;
const PI_BACKOFF_LIMIT_SECONDS = 60;
const MAX_RETRY_AFTER_SECONDS = 86400;
const QUOTA_CODES = new Set([
    "usage_limit_reached",
    "subscription_sharing_usage_limit_exceeded",
    "insufficient_quota",
    "quota_exceeded",
    "organization_usage_limit_exceeded",
    "api_key_spend_limit_exceeded",
]);
const SUBSCRIPTION_LIMIT_MESSAGE = "The ChatGPT user has reached their Subscription Sharing usage limit.";

class RelayFailure extends Error {
    constructor(category, retryAfterSeconds) {
        super(category);
        this.category = category;
        this.retryAfterSeconds = retryAfterSeconds;
    }
}

function retryAfterSeconds(value) {
    if (typeof value !== "string") return undefined;
    if (/^\d+$/.test(value)) return Math.min(Number(value), MAX_RETRY_AFTER_SECONDS);
    if (!/^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$/.test(value)) return undefined;
    const seconds = Math.ceil((Date.parse(value) - Date.now()) / 1000);
    return Number.isNaN(seconds) ? undefined : Math.max(0, Math.min(seconds, MAX_RETRY_AFTER_SECONDS));
}

function isQuotaError(prefix) {
    if (!prefix?.length || prefix.length === QUOTA_PREFIX_BYTES) return false;
    let error;
    try {
        error = JSON.parse(prefix.toString("utf8"))?.error;
    } catch {
        return false;
    }
    return QUOTA_CODES.has(error?.code) || QUOTA_CODES.has(error?.type)
        || error?.message === SUBSCRIPTION_LIMIT_MESSAGE;
}

function forwardResponse(upstream, response, callback, refuse) {
    const status = response.statusCode;
    const auth = (status >= 300 && status < 400) || status === 401 || status === 403;
    const clientError = status >= 400 && status < 500;
    const retry = clientError ? retryAfterSeconds(response.headers["retry-after"]) : undefined;
    const longBackoff = status === 429 && retry > PI_BACKOFF_LIMIT_SECONDS;
    const finish = (prefix) => {
        let error;
        if (longBackoff || isQuotaError(prefix)) {
            error = new RelayFailure("quota", retry);
        } else if (auth) {
            error = new RelayFailure("auth");
        }
        if (error) {
            refuse(error);
            response.destroy();
            upstream.destroy(error);
        } else {
            if (prefix?.length) response.unshift(prefix);
            callback(response);
        }
    };
    if (!clientError || longBackoff) {
        finish();
        return;
    }
    // Only parse JSON within the bounded prefix, then replay it for ordinary responses.
    const onError = (error) => upstream.destroy(error);
    const onEnd = () => {
        response.removeListener("readable", onReadable);
        response.removeListener("error", onError);
        finish();
    };
    const onReadable = () => {
        const prefix = response.read(QUOTA_PREFIX_BYTES);
        if (prefix === null) return;
        response.removeListener("readable", onReadable);
        response.removeListener("end", onEnd);
        response.removeListener("error", onError);
        finish(prefix);
    };
    response.on("error", onError);
    response.once("end", onEnd);
    response.on("readable", onReadable);
}

function codexAccount(token) {
    const parts = token.split(".");
    if (parts.length !== 3) throw new Error("Invalid Codex OAuth token");
    const claims = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8"));
    const account = claims[CODEX_ACCOUNT_CLAIM]?.chatgpt_account_id;
    if (typeof account !== "string" || !/^[a-zA-Z0-9_-]+$/.test(account)) throw new Error("Invalid Codex account ID");
    return account;
}

// The upstream resolver drops the source marker. Check it while it is still
// available. Build any required account header from the refreshed bearer.
export function oauthOnly(runtime, provider) {
    return async (requested) => {
        if (requested !== provider) throw new Error("route refused");
        const result = await runtime.getAuth(provider);
        const apiKey = result?.auth?.apiKey;
        if (result?.source !== "OAuth" || typeof apiKey !== "string" || !apiKey) throw new Error("OAuth required");
        return provider === "openai-codex"
            ? { apiKey, headers: { "chatgpt-account-id": codexAccount(apiKey) } }
            : { apiKey };
    };
}

async function oauthResolver(config, candidates) {
    delete process.env.OPENAI_API_KEY;
    delete process.env.XAI_API_KEY;
    const authPath = join(config.agentDir, "auth.json");
    const saved = JSON.parse(await readFile(authPath, "utf8"));
    const provider = candidates.find((id) => saved[id]?.type === "oauth");
    if (!provider) throw new Error("OAuth required");
    const { ModelRuntime } = await import(pathToFileURL(join(config.piPackageRoot, "dist", "index.js")).href);
    // Empty scratch model stores avoid evaluating caller model key commands or
    // alternate provider definitions. The auth store stays at the caller.
    const runtime = await ModelRuntime.create({
        authPath, modelsPath: join(config.scratch, "models.json"),
        modelsStorePath: join(config.scratch, "models-store.json"), refreshOnCreate: false,
    });
    return { provider, resolveAuth: oauthOnly(runtime, provider) };
}

async function guest(toolkit, provider, proxyPort, agentDir) {
    if (!Object.hasOwn(ENDPOINTS, provider)) throw new RelayFailure("route");
    const endpoint = ENDPOINTS[provider];
    const { sandboxModels, sandboxAuth } = await import(pathToFileURL(join(toolkit, "plan.mjs")).href);
    const { loadPolicy } = await import(pathToFileURL(join(toolkit, "policy.mjs")).href);
    const policy = loadPolicy();
    const plan = {
        policy: { ...policy, network: { ...policy.network, proxyPort } },
        providers: { [provider]: { path: endpoint.path, credentialType: "oauth" } },
    };
    await mkdir(agentDir, { recursive: true, mode: 0o700 });
    const auth = sandboxAuth(plan);
    if (provider === "openai-codex") {
        // Pi's Codex transport reads the account claim before it sends the request.
        // The proxy replaces both the synthetic account and the placeholder bearer.
        const payload = Buffer.from(JSON.stringify({
            [CODEX_ACCOUNT_CLAIM]: { chatgpt_account_id: "phase-loop-placeholder" },
        })).toString("base64");
        const header = Buffer.from(JSON.stringify({ alg: "none" })).toString("base64url");
        auth[provider].access = header + "." + payload + ".";
        await writeFile(join(agentDir, "settings.json"), '{"transport":"sse"}', { mode: 0o600, flag: "wx" });
    }
    await writeFile(join(agentDir, "auth.json"), JSON.stringify(auth), { mode: 0o600, flag: "wx" });
    await writeFile(join(agentDir, "models.json"), JSON.stringify(sandboxModels(plan)), { mode: 0o600, flag: "wx" });
}

function proof(key, role, nonce) {
    return createHmac("sha256", key).update("phase-loop-pi-oauth:" + role).update(nonce).digest();
}

async function readKey(dir, remove = false) {
    const path = join(dir, "relay-key");
    const key = await readFile(path);
    if (remove) await unlink(path);
    if (key.length !== KEY_BYTES) throw new RelayFailure("link");
    return key;
}

// Read exactly the handshake bytes, leaving any coalesced protocol data in
// the socket. A peer cannot extend the deadline by sending one byte at a time.
function readPrefix(socket, length, timeoutMs) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(failed, timeoutMs);
        function cleanup() {
            clearTimeout(timer);
            socket.off("readable", read);
            socket.off("error", failed);
            socket.off("end", failed);
            socket.off("close", failed);
        }
        function failed() {
            cleanup();
            reject(new RelayFailure("link"));
        }
        function read() {
            const data = socket.read(length);
            if (data === null) return;
            cleanup();
            if (data.length === length) resolve(data);
            else reject(new RelayFailure("link"));
        }
        socket.on("readable", read);
        socket.once("error", failed);
        socket.once("end", failed);
        socket.once("close", failed);
        if (socket.destroyed || socket.readableEnded) failed();
    });
}

async function listen(toolkit, port, seconds) {
    const key = await readKey(toolkit, true);
    const pending = new Set();
    let accepted = false;
    await new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
            for (const socket of pending) socket.destroy();
            server.close();
            reject(new RelayFailure("link"));
        }, seconds * 1000);
        const server = createServer((socket) => {
            // Keep a socket error handler throughout handshake and forwarding.
            socket.on("error", () => socket.destroy());
            if (accepted || pending.size >= 32) return socket.destroy();
            pending.add(socket);
            socket.once("close", () => pending.delete(socket));
            readPrefix(socket, 2 * KEY_BYTES, GUEST_HANDSHAKE_MS).then((hello) => {
                const nonce = hello.subarray(0, KEY_BYTES);
                if (accepted || !timingSafeEqual(hello.subarray(KEY_BYTES), proof(key, "caller", nonce))) {
                    socket.destroy();
                    return;
                }
                accepted = true;
                pending.delete(socket);
                for (const other of pending) other.destroy();
                clearTimeout(timer);
                server.close();
                socket.write(proof(key, "guest", nonce));
                key.fill(0);
                // The pinned relay uses stdio here. It never exposes a second
                // listener that could bypass the authentication step.
                const relay = spawn(process.execPath, [join(toolkit, "remote-inner.mjs")], {
                    stdio: ["pipe", "pipe", "ignore"],
                });
                socket.once("close", () => relay.stdin.end());
                relay.once("error", reject);
                relay.stdin.on("error", () => socket.destroy());
                relay.stdout.on("error", () => socket.destroy());
                relay.once("close", (code) => code === 0 ? resolve() : reject(new RelayFailure("link")));
                socket.pipe(relay.stdin);
                relay.stdout.pipe(socket);
            }).catch(() => socket.destroy());
        });
        server.once("error", (error) => {
            clearTimeout(timer);
            reject(error);
        });
        server.listen(port, "127.0.0.1", () => {
            process.stdout.write("phase-loop OAuth: listening 127.0.0.1:" + server.address().port + "\n");
        });
    });
}

async function authenticate(socket, connected, key, replyTimeoutMs) {
    try {
        await connected;
        const nonce = randomBytes(KEY_BYTES);
        socket.write(Buffer.concat([nonce, proof(key, "caller", nonce)]));
        const answer = await readPrefix(socket, KEY_BYTES, replyTimeoutMs);
        if (!timingSafeEqual(answer, proof(key, "guest", nonce))) throw new RelayFailure("link");
    } finally {
        key.fill(0);
    }
}

async function caller(config) {
    if (!Object.hasOwn(ROUTES, config.route)) throw new RelayFailure("route");
    const candidates = ROUTES[config.route];
    const load = (file) => import(pathToFileURL(join(config.toolkit, file)).href);
    const { createCredentialProxy } = await load("cred-proxy.mjs");
    const { createChannelMux, encodeFrame, FrameDecoder, PROTOCOL_VERSION } = await load("link.mjs");
    const { loadPolicy } = await load("policy.mjs");
    const key = await readKey(config.scratch);
    const socket = createConnection({ host: "127.0.0.1", port: config.port });
    const connected = new Promise((resolve) => socket.once("connect", resolve));
    const send = (frame) => {
        if (socket.writableLength > 2 * 1024 * 1024) {
            socket.destroy();
            return false;
        }
        return socket.write(encodeFrame(frame));
    };
    const decoder = new FrameDecoder({ maxFrameBytes: loadPolicy().remote.link.maxFrameBytes });
    let failure;
    let proxy;
    const mux = createChannelMux({
        side: "launcher", send, maxConnections: 16,
        onOpen: (stream) => proxy.emit("connection", stream),
        onOverflow: () => { failure ??= "link"; },
    });
    const nonce = randomBytes(16).toString("hex");
    const runId = randomBytes(16).toString("hex");
    try {
        return await new Promise((resolve, reject) => {
            let started = false;
            socket.on("error", () => reject(new RelayFailure("link")));
            socket.on("close", () => reject(new RelayFailure("link")));
            decoder.on("error", () => reject(new RelayFailure("link")));
            decoder.on("data", (frame) => {
                try {
                    if (!started) {
                        if (frame.type !== "hello" || frame.body.version !== PROTOCOL_VERSION
                            || frame.body.nonce !== nonce || frame.body.runId !== runId) throw new RelayFailure("link");
                        started = true;
                        send({ type: "start", body: {} });
                    } else if (frame.type === "exit") {
                        if (failure) throw new RelayFailure(failure);
                        if (frame.body.code !== 0 || frame.body.signal) throw new RelayFailure("exit");
                        resolve();
                    } else if (["open", "data", "end"].includes(frame.type)) {
                        mux.handle(frame);
                    } else if (frame.type !== "output" && frame.type !== "ping") {
                        throw new RelayFailure("link");
                    }
                } catch (error) {
                    reject(error);
                }
            });
            void (async () => {
                await authenticate(socket, connected, key, config.handshakeReplyTimeoutMs);
                socket.pipe(decoder);
                let provider, resolveAuth;
                try {
                    ({ provider, resolveAuth } = await oauthResolver(config, candidates));
                    await resolveAuth(provider);
                } catch {
                    throw new RelayFailure("auth");
                }
                const endpoint = ENDPOINTS[provider];
                proxy = createCredentialProxy({
                    routes: { [provider]: endpoint }, resolveAuth,
                    log: (message) => { failure ??= message.startsWith("credential_") ? "auth" : "refused"; },
                    forward: (opts, callback) => {
                        const upstream = httpsRequest(opts, (response) => {
                            forwardResponse(upstream, response, callback, (error) => {
                                if (error.category === "quota") reject(error);
                                else failure ??= error.category;
                            });
                        });
                        return upstream;
                    },
                });
                const handler = proxy.listeners("request")[0];
                proxy.removeListener("request", handler);
                proxy.on("request", (req, res) => {
                    if (req.method !== "POST" || !endpoint.inference.some((path) => req.url === "/" + provider + path)) {
                        failure ??= "route";
                        res.writeHead(403, { connection: "close" }).end();
                        return;
                    }
                    handler(req, res);
                });
                const argv = [
                    "sh", "-eu", "-c",
                    'umask 077; node "$1/phase-loop-oauth.mjs" guest "$1" "$2" "$3" "$4"; shift 4; exec "$@"',
                    "phase-loop-oauth", config.guestRelay, provider, String(config.proxyPort),
                    config.env.PI_CODING_AGENT_DIR, ...config.argv, "--provider", provider,
                ];
                send({
                    type: "hello",
                    body: {
                        version: PROTOCOL_VERSION, nonce, runId, trees: [], scratch: config.guestScratch,
                        proxyPort: config.proxyPort, maxConnections: 16, argv,
                        cwd: config.guestCwd, env: config.env, changes: "none",
                    },
                });
            })().catch(reject);
        });
    } finally {
        key.fill(0);
        mux.closeAll();
        socket.destroy();
    }
}

async function main(args) {
    const [mode, ...tail] = args;
    if (mode === "guest") {
        const [toolkit, route, port, agentDir] = tail;
        return guest(toolkit, route, Number(port), agentDir);
    }
    if (mode === "listen") {
        const [toolkit, port, seconds] = tail;
        return listen(toolkit, Number(port), Number(seconds));
    }
    if (mode === "caller") {
        const [configPath] = tail;
        return caller(JSON.parse(await readFile(configPath, "utf8")));
    }
    throw new RelayFailure("refused");
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
    main(process.argv.slice(2)).catch((error) => {
        const category = error instanceof RelayFailure && FAILURE_CATEGORIES.has(error.category)
            ? error.category : "refused";
        const retry = category === "quota" && error.retryAfterSeconds !== undefined
            ? ":" + error.retryAfterSeconds : "";
        process.stderr.write("PI_OAUTH_ERROR:" + category + retry + "\n", () => process.exit(1));
    });
}
