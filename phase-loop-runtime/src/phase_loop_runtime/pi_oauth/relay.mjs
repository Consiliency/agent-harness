// Caller and guest entry points for the pinned agent-toolkit channel relay.
import { randomBytes } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { request as httpsRequest } from "node:https";
import { createConnection } from "node:net";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const ROUTES = Object.freeze({
    openai: { origin: "https://api.openai.com", path: "/v1", inference: ["/v1/responses"] },
    xai: { origin: "https://api.x.ai", path: "/v1", inference: ["/v1/responses", "/v1/chat/completions"] },
});

function routeConfig(route) {
    if (!Object.hasOwn(ROUTES, route)) throw new Error("route refused");
    return ROUTES[route];
}

// The upstream resolver drops the source marker. Check it while it is still
// available, and return only the OAuth bearer, never host model headers.
export function oauthOnly(runtime, route) {
    routeConfig(route);
    return async (provider) => {
        if (provider !== route) throw new Error("route refused");
        const result = await runtime.getAuth(route);
        if (result?.source !== "OAuth" || !result.auth?.apiKey) throw new Error("OAuth required");
        return { apiKey: result.auth.apiKey };
    };
}

async function oauthResolver(config) {
    delete process.env.OPENAI_API_KEY;
    delete process.env.XAI_API_KEY;
    const authPath = join(config.agentDir, "auth.json");
    const saved = JSON.parse(await readFile(authPath, "utf8"));
    if (saved[config.route]?.type !== "oauth") throw new Error("OAuth required");
    const { ModelRuntime } = await import(pathToFileURL(join(config.piPackageRoot, "dist", "index.js")).href);
    // Empty scratch model stores avoid evaluating caller model key commands or
    // alternate provider definitions. The auth store stays at the caller.
    const runtime = await ModelRuntime.create({
        authPath, modelsPath: join(config.scratch, "models.json"),
        modelsStorePath: join(config.scratch, "models-store.json"), refreshOnCreate: false,
    });
    return oauthOnly(runtime, config.route);
}

async function guest(toolkit, route, proxyPort, agentDir) {
    const endpoint = routeConfig(route);
    const { sandboxModels, sandboxAuth } = await import(pathToFileURL(join(toolkit, "plan.mjs")).href);
    const { loadPolicy } = await import(pathToFileURL(join(toolkit, "policy.mjs")).href);
    const policy = loadPolicy();
    const plan = {
        policy: { ...policy, network: { ...policy.network, proxyPort } },
        providers: { [route]: { path: endpoint.path, credentialType: "oauth" } },
    };
    await mkdir(agentDir, { recursive: true, mode: 0o700 });
    await writeFile(join(agentDir, "auth.json"), JSON.stringify(sandboxAuth(plan)), { mode: 0o600, flag: "wx" });
    await writeFile(join(agentDir, "models.json"), JSON.stringify(sandboxModels(plan)), { mode: 0o600, flag: "wx" });
}

async function caller(config) {
    const endpoint = routeConfig(config.route);
    const load = (file) => import(pathToFileURL(join(config.toolkit, file)).href);
    const { createCredentialProxy } = await load("cred-proxy.mjs");
    const { createChannelMux, encodeFrame, FrameDecoder, PROTOCOL_VERSION } = await load("link.mjs");
    const { loadPolicy } = await load("policy.mjs");
    const resolveAuth = await oauthResolver(config);
    await resolveAuth(config.route);
    let failed = false;
    const proxy = createCredentialProxy({
        routes: { [config.route]: endpoint }, resolveAuth,
        log: () => { failed = true; },
        forward: (opts, callback) => {
            const upstream = httpsRequest(opts, (response) => {
                if ((response.statusCode >= 300 && response.statusCode < 400)
                    || response.statusCode === 401 || response.statusCode === 403) {
                    failed = true;
                    response.destroy();
                    upstream.destroy(new Error("OAuth inference refused"));
                    return;
                }
                callback(response);
            });
            return upstream;
        },
    });
    const handler = proxy.listeners("request")[0];
    proxy.removeListener("request", handler);
    proxy.on("request", (req, res) => {
        if (req.method !== "POST" || !endpoint.inference.some((path) => req.url === "/" + config.route + path)) {
            failed = true;
            res.writeHead(403, { connection: "close" }).end();
            return;
        }
        handler(req, res);
    });

    const socket = createConnection({ host: "127.0.0.1", port: config.port });
    const send = (frame) => {
        if (socket.writableLength > 2 * 1024 * 1024) {
            socket.destroy(new Error("forward output exceeded the limit"));
            return false;
        }
        return socket.write(encodeFrame(frame));
    };
    const decoder = new FrameDecoder({ maxFrameBytes: loadPolicy().remote.link.maxFrameBytes });
    const mux = createChannelMux({
        side: "launcher", send, maxConnections: 16,
        onOpen: (stream) => proxy.emit("connection", stream),
        onOverflow: () => { failed = true; },
    });
    const nonce = randomBytes(16).toString("hex");
    const runId = randomBytes(16).toString("hex");
    try {
        return await new Promise((resolve, reject) => {
            let started = false;
            socket.on("error", reject);
            socket.on("close", () => reject(new Error("forward closed before exit")));
            decoder.on("error", reject);
            decoder.on("data", (frame) => {
                try {
                    if (!started) {
                        if (frame.type !== "hello" || frame.body.version !== PROTOCOL_VERSION
                            || frame.body.nonce !== nonce || frame.body.runId !== runId) throw new Error("hello refused");
                        started = true;
                        send({ type: "start", body: {} });
                    } else if (frame.type === "exit") {
                        if (frame.body.code !== 0 || frame.body.signal || failed) throw new Error("Pi lane failed");
                        resolve();
                    } else if (["open", "data", "end"].includes(frame.type)) {
                        mux.handle(frame);
                    } else if (frame.type !== "output" && frame.type !== "ping") {
                        throw new Error("unexpected relay frame");
                    }
                } catch (error) {
                    reject(error);
                }
            });
            socket.pipe(decoder);
            socket.once("connect", () => send({
                type: "hello",
                body: {
                    version: PROTOCOL_VERSION, nonce, runId, trees: [], scratch: config.guestScratch,
                    proxyPort: config.proxyPort, maxConnections: 16, argv: config.argv,
                    cwd: config.guestCwd, env: config.env, changes: "none",
                },
            }));
        });
    } finally {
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
    if (mode === "caller") {
        const [configPath] = tail;
        return caller(JSON.parse(await readFile(configPath, "utf8")));
    }
    throw new Error("invalid relay mode");
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
    main(process.argv.slice(2)).catch(() => {
        process.stderr.write("OpenShell Pi OAuth relay refused or failed\n");
        process.exitCode = 1;
    });
}
