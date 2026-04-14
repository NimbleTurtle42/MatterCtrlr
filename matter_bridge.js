/**
 * matter_bridge.js — Matter Controller Bridge (matter.js v0.11)
 *
 * One JSON object per line on stdin → one JSON object per line on stdout.
 * Commands: ping | commission | on_off | brightness | color
 */
import { readFileSync, writeFileSync, existsSync, mkdirSync, rmSync, readdirSync } from "fs";
import { resolve, dirname }   from "path";
import { fileURLToPath, pathToFileURL } from "url";
import { createInterface }    from "readline";
import { spawn }              from "child_process";

import { NodeJsEnvironment }  from "@matter/nodejs";
import { NodeJsNetwork }      from "@matter/nodejs";
import { ServerNode }         from "@matter/node";
import { ManualPairingCodeCodec } from "@matter/types";
import { Logger, NetInterfaceSet, TransportInterfaceSet } from "@matter/general";
import { FieldElement }       from "@matter/model";
import { SubscriptionClient, InteractionServer, ControllerDiscovery, PeerDataStore, PeerSet, SessionManager, ClusterClient, FabricAuthority } from "@matter/protocol";
import { NodePeerStore } from "@matter/node";
import { EndpointNumber } from "@matter/types";

// ── Bug 4 — SubscriptionClient / InteractionServer mismatch ───────────────
// InteractionClient's constructor checks:
//   exchangeProvider.getProtocolHandler(INTERACTION_PROTOCOL_ID) instanceof SubscriptionClient
// but ServerNetworkRuntime registers TransactionalInteractionServer (extends InteractionServer)
// for INTERACTION_PROTOCOL_ID — not a SubscriptionClient.  Commissioning immediately crashes
// with "Subscription protocol handler 1 missing or unexpected type."
//
// Commissioning over PASE never actually uses subscription methods, but the constructor
// check is unconditional.  Fix:
//   1. Add SubscriptionClient instance methods to InteractionServer.prototype (WeakMap-backed).
//   2. Override Symbol.hasInstance on SubscriptionClient so instanceof accepts InteractionServer.
{
    const _subState = new WeakMap();
    const _getS = (srv) => {
        if (!_subState.has(srv)) _subState.set(srv, { listeners: new Map(), timers: new Map() });
        return _subState.get(srv);
    };
    Object.assign(InteractionServer.prototype, {
        get subscriptionListeners()       { return _getS(this).listeners; },
        registerSubscriptionListener(id, fn) { _getS(this).listeners.set(id, fn); },
        removeSubscriptionListener(id)    { _getS(this).listeners.delete(id); },
        registerSubscriptionUpdateTimer(id, t) { _getS(this).timers.set(id, t); },
        removeSubscriptionUpdateTimer(id) {
            const s = _getS(this);
            s.timers.get(id)?.stop();
            s.timers.delete(id);
        },
    });
    // Make `instance instanceof SubscriptionClient` return true for InteractionServer instances.
    Object.defineProperty(SubscriptionClient, Symbol.hasInstance, {
        value: (instance) => instance != null && typeof instance.registerSubscriptionListener === "function",
        configurable: true,
    });
    process.stderr.write("[bridge] SubscriptionClient / InteractionServer patched\n");
}

// ── Bug 5b — NodePeerStore.createNodeStore throws during CASE channel open ─────
// When the CASE session is established, ChannelManager fires a "channel added"
// event.  PeerSet.#addOrUpdatePeer() is called; if the peer is not yet in
// #peersByAddress (it won't be — peerAddress is only written after full
// commissioning completes) it calls this.#store.createNodeStore() which
// NodePeerStore intentionally throws.  Patch to return a stub PeerDataStore.
NodePeerStore.prototype.createNodeStore = async () => new PeerDataStore();
process.stderr.write("[bridge] NodePeerStore.createNodeStore patched\n");

// ── Bug 5c — NOC-commitment delay must precede ALL CASE paths ─────────────────
// After AddNOC returns, the device needs a few seconds to commit the NOC to
// flash and start its CASE responder.  The delay must be applied before any
// CASE attempt (Sigma1 send), regardless of which internal path is taken:
//   • discoverOperationalDevice (used when peer is not yet in #peersByAddress)
//   • #reconnectKnownAddress     (used when peer IS already in #peersByAddress)
//
// PeerSet.prototype.connect is the single outer entry point for both paths, so
// patching it with a guard on _pendingCommissionIp is the reliable interception
// point.  5 seconds gives the LEDVANCE Smart+ bulb comfortable margin.
{
    const _origPeerSetConnect = PeerSet.prototype.connect;
    PeerSet.prototype.connect = async function (address, discoveryOptions, allowUnknownPeer) {
        if (_pendingCommissionIp !== null) {
            process.stderr.write(`[bridge] PeerSet.connect: delaying 5 s for NOC commitment (${_pendingCommissionIp})\n`);
            await new Promise(r => setTimeout(r, 5000));
            process.stderr.write(`[bridge] PeerSet.connect: delay done, proceeding with CASE\n`);
        }
        return _origPeerSetConnect.call(this, address, discoveryOptions, allowUnknownPeer);
    };
    process.stderr.write("[bridge] PeerSet.prototype.connect patched (NOC delay)\n");
}

// ── Bug 5d — stale CASE resumption record causes NO_SHARED_TRUST_ROOTS ────────
// CaseClient.pair() calls sessions.saveResumptionRecord() as soon as CASE
// Sigma1/2/3 completes — before #pair() returns, before setChannel(), before
// CommissioningComplete.  If that commissioning attempt then fails (e.g. the
// previous "Node store creation not supported" bug), the resumption record is
// left in matter-storage.  The device subsequently rolls back its NOC when the
// failsafe expires.  On the NEXT commissioning attempt, CaseClient.pair() finds
// the stale resumption record and sends Sigma1 with a resumptionId. The device
// no longer has our fabric → responds with NO_SHARED_TRUST_ROOTS.
//
// Fix: during commissioning (_pendingCommissionIp is set), suppress
// findResumptionRecordByAddress so CaseClient always does a full exchange.
// The stale record is overwritten once the new CASE exchange completes.
{
    const _origFindResumption = SessionManager.prototype.findResumptionRecordByAddress;
    SessionManager.prototype.findResumptionRecordByAddress = function (address) {
        if (_pendingCommissionIp !== null) {
            process.stderr.write(`[bridge] findResumptionRecordByAddress: suppressed during commissioning\n`);
            return undefined;
        }
        return _origFindResumption.call(this, address);
    };
    process.stderr.write("[bridge] SessionManager.findResumptionRecordByAddress patched (suppress stale resume)\n");
}

// ── Bug 5 — operational mDNS discovery times out on Windows (CASE Reconnect) ──
// After AddNOC, ControllerCommissioner step 12.1 "Reconnect" calls
// PeerSet.connect() → ControllerDiscovery.discoverOperationalDevice() which
// waits up to 120 s for an mDNS announcement from the device.  On Windows the
// WiFi-bridged multicast never reaches us, so it always times out.
//
// Fix: when we already know the device IP (from the pre-scanner), intercept
// discoverOperationalDevice() and return the known IP immediately.
// _pendingCommissionIp is set just before commission() and cleared after.
let _pendingCommissionIp = null;
{
    const _origDiscover = ControllerDiscovery.discoverOperationalDevice.bind(ControllerDiscovery);
    ControllerDiscovery.discoverOperationalDevice = async (fabric, peerNodeId, scanner, timeoutSeconds, ignoreExistingRecords) => {
        if (_pendingCommissionIp !== null) {
            const ip = _pendingCommissionIp;
            // Delay is now handled upstream in PeerSet.prototype.connect (Bug 5c patch).
            process.stderr.write(`[bridge] discoverOperationalDevice: skipping mDNS, using known IP ${ip}\n`);
            return { addresses: [{ type: "udp", ip, port: 5540 }] };
        }
        return _origDiscover(fabric, peerNodeId, scanner, timeoutSeconds, ignoreExistingRecords);
    };
    process.stderr.write("[bridge] ControllerDiscovery.discoverOperationalDevice patched\n");
}

// ── Bug 7 — FabricAuthority.createFabric() never persists the new fabric ──────
// FabricAuthority.createFabric() calls FabricManager.addFabric(fabric) but does
// NOT call persistFabrics() afterwards.  The controller fabric lives only in
// memory and is lost on restart.  On the next run, FabricManager.#fabrics is
// empty; when CommissioningClient calls FabricManager.for(fabricIndex) for a
// previously-commissioned peer, it throws "Cannot access fabric for unknown index 1".
//
// Fix: wrap createFabric to call fabric.persist(false) after creation.
// By the time createFabric() returns, FabricManager.#addFabric() has already set
// fabric.persistCallback = () => persistFabrics(), so fabric.persist(false)
// flushes the fabric table to the fabrics.fabrics storage file immediately.
{
    const _origCreateFabric = FabricAuthority.prototype.createFabric;
    FabricAuthority.prototype.createFabric = async function (...args) {
        const fabric = await _origCreateFabric.apply(this, args);
        await fabric.persist(false);
        process.stderr.write(`[bridge] FabricAuthority.createFabric: fabric ${fabric.fabricIndex} persisted\n`);
        return fabric;
    };
    process.stderr.write("[bridge] FabricAuthority.createFabric patched (persist on create)\n");
}

// ── Windows mDNS multicast fix ─────────────────────────────────────────────
// Two bugs in NodeJsNetwork prevent matter.js from receiving IPv4 multicast
// on Windows when the source device is on a different interface (e.g. WiFi):
//
// Bug 1 – getMembershipMulticastInterfaces returns [undefined] for IPv4.
//   socket.addMembership("224.0.0.251", undefined) may only join the OS-default
//   multicast interface.  Returning "0.0.0.0" explicitly joins ALL interfaces.
//
// Bug 2 – getNetInterfaceZoneIpv6Internal returns undefined on Windows for
//   interfaces that have no link-local IPv6 address (common on IPv4-only LANs).
//   NodeJsUdpChannel.onData then silently drops every packet whose source IP
//   maps to that interface, so mDNS responses from the bulb are never processed.
//
// Both patches must be applied before ServerNode.create() / start().
const _origGetMembership = NodeJsNetwork.getMembershipMulticastInterfaces.bind(NodeJsNetwork);
NodeJsNetwork.getMembershipMulticastInterfaces = (netInterface, ipv4) => {
    if (ipv4) return ["0.0.0.0"];      // join on ALL IPv4 interfaces
    return _origGetMembership(netInterface, ipv4);
};

const _origGetZone = NodeJsNetwork.getNetInterfaceZoneIpv6Internal?.bind(NodeJsNetwork);
if (_origGetZone) {
    NodeJsNetwork.getNetInterfaceZoneIpv6Internal = (netInterface, netInterfaceInfos) => {
        const zone = _origGetZone(netInterface, netInterfaceInfos);
        // On Windows the original returns undefined when the interface has no
        // link-local IPv6 address.  Fall back to the interface name so that the
        // onData guard (netInterface !== undefined) does not drop IPv4 packets.
        return zone ?? netInterface;
    };
}

// ── CommissioningClient schema fix ─────────────────────────────────────────────
// matter.js v0.11 bug: CommissioningClient.schema uses FieldElement type "number"
// (a TypeScript type name, not a valid Matter type), which causes the Datasource
// supervisor to throw "Cannot determine metatype for type 'number'" when any
// commissioning state write is attempted during ClientNode initialization.
// Fix: replace the "ttl" field with type "uint32" before creating any ClientNode.
{
    const ccMod = await import(pathToFileURL(
        resolve(dirname(fileURLToPath(import.meta.url)),
            "node_modules/@matter/node/dist/esm/behavior/system/commissioning/CommissioningClient.js")
    ).href);
    const schema = ccMod.CommissioningClient.schema;
    const children = schema.children;
    const ttlIdx = children.findIndex(c => c.name === "ttl");
    if (ttlIdx >= 0) {
        children[ttlIdx] = FieldElement({ name: "ttl", type: "uint32", quality: "N" });
        process.stderr.write("[bridge] CommissioningClient.schema.ttl patched: number → uint32\n");
    }
}

// Redirect all matter.js logs to stderr so stdout stays clean for our JSON protocol.
Logger.log = (_level, msg) => process.stderr.write(msg + "\n");

const __dirname    = dirname(fileURLToPath(import.meta.url));
const STORAGE_DIR  = resolve(__dirname, "matter-storage");
const DEVICES_FILE = resolve(__dirname, "devices.json");
const ID_MAP_FILE  = resolve(__dirname, "matter-storage", "id_map.json");
const SCANNER_MJS  = resolve(__dirname, "matter_scanner.mjs");

// ── Persistence ───────────────────────────────────────────────────────────────
const loadDevices = () => { try { return existsSync(DEVICES_FILE) ? JSON.parse(readFileSync(DEVICES_FILE,"utf-8")) : []; } catch { return []; }};
const saveDevices = d  => writeFileSync(DEVICES_FILE, JSON.stringify(d, null, 2), "utf-8");
const loadIdMap   = () => { try { return existsSync(ID_MAP_FILE)  ? JSON.parse(readFileSync(ID_MAP_FILE, "utf-8")) : {}; } catch { return {}; }};
const saveIdMap   = m  => writeFileSync(ID_MAP_FILE,  JSON.stringify(m, null, 2), "utf-8");

// ── I/O ───────────────────────────────────────────────────────────────────────
const ok   = (extra={}) => process.stdout.write(JSON.stringify({ok:true,  ...extra}) + "\n");
const fail = e           => process.stdout.write(JSON.stringify({ok:false, error:String(e)}) + "\n");

// ── Manual Pairing Code decoder — delegates to @matter/types for correctness ──
function decodeManualCode(code) {
    // ManualPairingCodeCodec validates checksum, handles both 11-digit and 21-digit forms.
    const parsed = ManualPairingCodeCodec.decode(code);
    return {
        passcode:          parsed.passcode,
        shortDiscriminator: parsed.shortDiscriminator,   // present for short-form codes
        discriminator:      parsed.discriminator,         // present for long-form codes
    };
}

// ── Storage integrity check ───────────────────────────────────────────────────
// Detects two forms of corruption and wipes the controller dir so matter.js
// regenerates a consistent set from scratch (requires recommissioning).
//
// Case A — rootKeyPair / fabrics[0].rootPublicKey mismatch:
//   rootCertBytes and root.operationalCredentials.fabrics have diverged across
//   runs (partial regeneration).  CASE fails with NO_SHARED_TRUST_ROOTS.
//
// Case B — FabricManager storage missing despite commissioned peers:
//   FabricAuthority.createFabric() never called persistFabrics() (Bug 7),
//   so fabrics.fabrics was never written.  On restart FabricManager is empty;
//   FabricManager.for(1) throws "Cannot access fabric for unknown index 1".
//   Detected by: peerAddress file exists but fabrics.fabrics does not.
function checkStorageIntegrity() {
    const hubDir      = resolve(STORAGE_DIR, "matter-hub-controller");
    const keyFile     = resolve(hubDir, "certificates.rootKeyPair");
    const fabricFile  = resolve(hubDir, "root.operationalCredentials.fabrics");
    const fmFile      = resolve(hubDir, "fabrics.fabrics");   // FabricManager storage

    if (!existsSync(keyFile)) return; // brand-new install — nothing to check

    const wipe = (reason) => {
        process.stderr.write(`[bridge] STORAGE INTEGRITY FAIL: ${reason} — wiping matter-hub-controller\n`);
        rmSync(hubDir, { recursive: true, force: true });
        process.stderr.write("[bridge] matter-hub-controller wiped; will regenerate on startup\n");
    };

    try {
        // ── Case B: commissioned peers exist but FabricManager storage is gone ──
        if (!existsSync(fmFile)) {
            // Check if any peer has a peerAddress (i.e. was successfully commissioned)
            let hasPeer = false;
            try {
                hasPeer = readdirSync(hubDir).some(f => /^nodes\..+\.root\.commissioning\.peerAddress$/.test(f));
            } catch { /* ignore */ }
            if (hasPeer) {
                wipe("commissioned peers exist but fabrics.fabrics is missing (Bug 7 — fabric never persisted)");
                return;
            }
        }

        // ── Case A: rootKeyPair / fabrics[0].rootPublicKey mismatch ─────────────
        if (!existsSync(fabricFile)) return; // no OperationalCredentials state yet — OK
        const keyData = JSON.parse(readFileSync(keyFile,    "utf-8"));
        const fabrics = JSON.parse(readFileSync(fabricFile, "utf-8"));
        const keyPub  = JSON.parse(keyData.publicKey).__value__;
        if (!Array.isArray(fabrics) || fabrics.length === 0) return;
        const fabPub  = JSON.parse(fabrics[0].rootPublicKey).__value__;
        if (keyPub !== fabPub) {
            wipe(`rootKeyPair.publicKey (${keyPub.slice(0,16)}…) ≠ fabrics[0].rootPublicKey (${fabPub.slice(0,16)}…)`);
            return;
        }

        process.stderr.write("[bridge] Storage integrity OK\n");
    } catch (e) {
        process.stderr.write(`[bridge] Storage integrity check error: ${e.message} — skipping\n`);
    }
}

// ── Bootstrap ServerNode (controller) ────────────────────────────────────────
let serverNode = null;

async function initMatter() {
    if (!existsSync(STORAGE_DIR)) mkdirSync(STORAGE_DIR, { recursive: true });
    checkStorageIntegrity();
    const env = NodeJsEnvironment();
    env.vars.set("storage.path", STORAGE_DIR);

    serverNode = await ServerNode.create(ServerNode.RootEndpoint, {
        environment: env,
        id:          "matter-hub-controller",
        network:     { port: 5541 },
    });
    await serverNode.start();

    // ── Sync TransportInterfaceSet → NetInterfaceSet ───────────────────────────
    // ServerNetworkRuntime.addTransports() registers UDP interfaces under
    // TransportInterfaceSet, but ControllerCommissioner.#initializePaseSecureChannel()
    // calls env.get(NetInterfaceSet).interfaceFor(ChannelType.UDP, "0.0.0.0").
    // These are separate environment entries.  Copy the interfaces across so
    // commissioning can open a UDP channel to the device.
    // ServerNode creates a child Environment; TransportInterfaceSet and
    // NetInterfaceSet are both registered on serverNode.env (the child),
    // not on the parent env we constructed above.
    const transportInterfaces = serverNode.env.get(TransportInterfaceSet);
    const netInterfaces       = serverNode.env.get(NetInterfaceSet);
    for (const iface of transportInterfaces) {
        netInterfaces.add(iface);
    }
    process.stderr.write(`[bridge] NetInterfaceSet synced (${[...netInterfaces].length} interface(s))\n`);

    // ── Eagerly initialize ControllerBehavior ─────────────────────────────────
    // ControllerBehavior is registered as a 💤 lazy behavior on ServerNode.
    // Its initialize() adds the mDNS scanner to ScannerSet — but only when first
    // accessed.  PeerSet.#connectOrDiscoverNode checks for an mDNS scanner
    // BEFORE it checks the known operational address, so any peer command issued
    // before something triggers ControllerBehavior fails with:
    //   "Cannot discover device without mDNS scanner."
    // Fix: force the behavior to initialize immediately after ServerNode starts.
    {
        const { ControllerBehavior } = await import(pathToFileURL(
            resolve(__dirname, "node_modules/@matter/node/dist/esm/behavior/system/controller/ControllerBehavior.js")
        ).href);
        await serverNode.act(async a => { await a.load(ControllerBehavior); });
        process.stderr.write("[bridge] ControllerBehavior initialized (mDNS scanner registered)\n");
    }
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function nextNodeId() {
    const devs  = loadDevices();
    const used  = new Set(devs.map(d => d.node_id));
    let id = 1; while (used.has(id)) id++;
    return id;
}

// ── Cluster lazy-loaders ──────────────────────────────────────────────────────
// @matter/types does not re-export cluster namespaces from its main entry point;
// import directly from the dist paths.  Loaded once and cached.
let _clusterDefs = null;
async function getClusterDefs() {
    if (!_clusterDefs) {
        const base = resolve(__dirname, "node_modules/@matter/types/dist/esm/clusters/");
        const [onOffMod, levelMod, colorMod] = await Promise.all([
            import(pathToFileURL(resolve(base, "on-off.js")).href),
            import(pathToFileURL(resolve(base, "level-control.js")).href),
            import(pathToFileURL(resolve(base, "color-control.js")).href),
        ]);
        _clusterDefs = {
            OnOff:        onOffMod.OnOff.Cluster,          // has on / off / toggle
            LevelControl: levelMod.LevelControl.Complete,  // has moveToLevel
            ColorControl: colorMod.ColorControl.Complete,  // has moveToHueAndSaturation
        };
    }
    return _clusterDefs;
}

// ── InteractionClient helper ──────────────────────────────────────────────────
// After commissioning, all cluster commands must go through InteractionClient +
// ClusterClient (not ep.act() which only touches local behavior state).
// PeerSet.initializeInteractionClient() reuses an existing CASE session or opens
// a new one using the stored operational address (no mDNS required on restart).
async function getInteractionClient(myNodeId) {
    const idMap = loadIdMap();
    const mId   = idMap[myNodeId];
    if (!mId) throw new Error(`Nœud ${myNodeId} inconnu — recommissionnez l'appareil.`);
    const clientNode = serverNode.nodes.get(mId);
    if (!clientNode) throw new Error(`Nœud ${myNodeId} non trouvé dans la fabric.`);

    // Wait for behaviors to finish initializing (storage reads, etc.)
    await clientNode.construction;

    // Read the peer address (fabricIndex + nodeId) from commissioning state.
    let peerAddress;
    await clientNode.act(a => { peerAddress = a.commissioning.state.peerAddress; });
    if (!peerAddress) throw new Error(`Nœud ${myNodeId} non commissionné (pas d'adresse peer).`);

    const peers = serverNode.env.get(PeerSet);
    return peers.initializeInteractionClient(peerAddress);
}

// ── mDNS pre-scanner ──────────────────────────────────────────────────────────
// Runs matter_scanner.mjs as a child process (separate socket quota, fresh
// dgram socket bound on 0.0.0.0 which reliably receives WiFi-bridged multicast
// on Windows).  Returns { instanceId, ip } or rejects after timeout.
function scanForInstanceId(timeoutMs = 20000) {
    return new Promise((resolve_p, reject_p) => {
        const child = spawn(process.execPath, [SCANNER_MJS, String(timeoutMs)], {
            stdio: ["ignore", "pipe", "pipe"],
        });

        let output = "";
        child.stdout.on("data", d => { output += d.toString("utf8"); });
        // Forward child stderr to our stderr (shows up in Python debug logs)
        child.stderr.on("data", d => { process.stderr.write(d); });

        child.on("close", () => {
            const line = output.trim();
            if (!line) { reject_p(new Error("Scanner: no output")); return; }
            try {
                const result = JSON.parse(line);
                if (result.found) resolve_p({ instanceId: result.instanceId, ip: result.ip });
                else              reject_p(new Error("Aucun appareil Matter en cours d'appairage trouvé."));
            } catch {
                reject_p(new Error(`Scanner: réponse invalide : ${line.slice(0, 80)}`));
            }
        });

        child.on("error", reject_p);
    });
}

// ── Commands ──────────────────────────────────────────────────────────────────
async function cmdPing() { ok({ message: "pong" }); }

// Lazy-load ClientNodeFactory via file URL to bypass @matter/node's exports map.
// This class is used as a service-locator key in serverNode.env.
let _ClientNodeFactory = null;
async function getClientNodeFactory() {
    if (!_ClientNodeFactory) {
        const modUrl = pathToFileURL(
            resolve(__dirname, "node_modules/@matter/node/dist/esm/node/client/ClientNodeFactory.js")
        ).href;
        const mod = await import(modUrl);
        _ClientNodeFactory = mod.ClientNodeFactory;
    }
    return _ClientNodeFactory;
}

async function cmdCommission({ name, pairing_code }) {
    if (!name || !pairing_code) { fail("name et pairing_code requis."); return; }
    let parsed;
    try   { parsed = decodeManualCode(pairing_code); }
    catch (e) { fail(`Code invalide : ${e.message}`); return; }

    const myNodeId = nextNodeId();
    try {
        // Phase 1 — find device IP+instanceId with our child-process scanner.
        // matter.js's mDNS scanner still can't receive packets from the Wi-Fi bulb
        // even after the NodeJsNetwork patches (the bulb's multicast response
        // doesn't reach matter.js's socket reliably on Windows).
        // When we have the IP, we bypass mDNS entirely using IP-based commissioning.
        let scanResult = null;
        try {
            scanResult = await scanForInstanceId(20000);
            process.stderr.write(`[pre-scan] found instance ${scanResult.instanceId} at ${scanResult.ip}\n`);
        } catch (e) {
            process.stderr.write(`[pre-scan] ${e.message} — falling back to mDNS discovery\n`);
        }

        let clientNode;

        if (scanResult?.ip) {
            // IP-based path: create a ClientNode with the known address pre-set so
            // CommissioningClient.commission() connects directly without mDNS.
            process.stderr.write(`[commission] IP path → ${scanResult.ip}:5540\n`);
            const ClientNodeFactory = await getClientNodeFactory();
            // serverNode.nodes must be accessed first — its getter runs the ClientNodes
            // constructor which registers ClientNodeFactory in the environment.
            const nodes = serverNode.nodes;
            const factory = serverNode.env.get(ClientNodeFactory);
            // Pass the IP through commissioning.descriptor.addresses.
            // CommissioningClient.initialize() calls RemoteDescriptor.toLongForm(descriptor, state)
            // which sets state.addresses.  The schema bug (ttl: "number") is fixed above.
            clientNode = factory.create({
                commissioning: {
                    descriptor: {
                        addresses: [{ type: "udp", ip: scanResult.ip, port: 5540 }],
                        CM: 2,   // Enhanced Commissioning Window
                    },
                },
            });
            nodes.add(clientNode);
            _pendingCommissionIp = scanResult.ip;
            try {
                await clientNode.commission({ passcode: parsed.passcode });
            } finally {
                _pendingCommissionIp = null;
            }
        } else {
            // mDNS fallback: let matter.js discover the device the normal way.
            process.stderr.write(`[commission] mDNS path (no IP from scanner)\n`);
            clientNode = await serverNode.nodes.commission({
                passcode:       parsed.passcode,
                timeoutSeconds: 150,
            });
        }

        // Persist the mapping between our sequential id and matter.js internal id
        const idMap = loadIdMap();
        idMap[myNodeId] = clientNode.id;
        saveIdMap(idMap);

        const devs = loadDevices();
        devs.push({ name, node_id: myNodeId, on: false, brightness: 100, color: "#FFFFFF", connected: true });
        saveDevices(devs);

        ok({ node_id: myNodeId, message: `Appareil '${name}' ajouté (nœud ${myNodeId}).` });
    } catch(e) {
        fail(`Commissionnement échoué : ${e.message || e}`);
    }
}

// ── Cluster command helpers ───────────────────────────────────────────────────
// All three helpers follow the same pattern:
//   1. getInteractionClient() → opens / reuses the CASE session to the device
//   2. ClusterClient(clusterDef, endpointId, interactionClient) → typed command object
//   3. call the command directly on the cluster client
//
// The LEDVANCE Smart+ exposes its light clusters on Matter endpoint 1.
// EndpointNumber(1) is cast to the required branded integer type.

async function cmdOnOff({ node_id, on }) {
    try {
        const { OnOff } = await getClusterDefs();
        const ic = await getInteractionClient(node_id);
        const cluster = ClusterClient(OnOff, EndpointNumber(1), ic);
        if (on) await cluster.on();
        else    await cluster.off();
        ok({ message: `Nœud ${node_id} ${on ? "allumé" : "éteint"}.` });
    } catch(e) { fail(`OnOff : ${e.message || e}`); }
}

async function cmdBrightness({ node_id, value }) {
    try {
        const { LevelControl } = await getClusterDefs();
        const ic    = await getInteractionClient(node_id);
        const cluster = ClusterClient(LevelControl, EndpointNumber(1), ic);
        // Use moveToLevelWithOnOff instead of moveToLevel:
        // moveToLevel respects the LevelControl Options.ExecuteIfOff flag.  On
        // LEDVANCE bulbs (ZigBee primary fabric, Matter secondary) that flag
        // defaults to 0, so moveToLevel is silently dropped whenever the Matter
        // cluster's internal on/off state is "off" — even if the physical bulb
        // is on because the ZigBee fabric turned it on.  moveToLevelWithOnOff
        // bypasses that check and always executes, giving full 0-254 range.
        const level = Math.round(Math.min(Math.max(value, 1), 100) / 100 * 254);
        await cluster.moveToLevelWithOnOff({ level, transitionTime: 0, optionsMask: 0, optionsOverride: 0 });
        ok({ message: `Luminosité ${value}% (level=${level}).` });
    } catch(e) { fail(`Brightness : ${e.message || e}`); }
}

async function cmdColor({ node_id, hue, sat }) {
    try {
        const { ColorControl } = await getClusterDefs();
        const ic = await getInteractionClient(node_id);
        const cluster = ClusterClient(ColorControl, EndpointNumber(1), ic);
        await cluster.moveToHueAndSaturation({
            hue:        Math.round(hue / 360 * 254),
            saturation: Math.round(sat / 100 * 254),
            transitionTime: 0, optionsMask: 0, optionsOverride: 0,
        });
        ok({ message: `Couleur H=${Math.round(hue)}° S=${Math.round(sat)}%.` });
    } catch(e) { fail(`Color : ${e.message || e}`); }
}

async function cmdColorTemp({ node_id, mireds }) {
    try {
        const { ColorControl } = await getClusterDefs();
        const ic = await getInteractionClient(node_id);
        const cluster = ClusterClient(ColorControl, EndpointNumber(1), ic);
        // Clamp to LEDVANCE Smart+ range: 154 Mireds (6500 K cool) – 370 Mireds (2700 K warm)
        const m = Math.round(Math.min(Math.max(mireds, 154), 370));
        await cluster.moveToColorTemperature({ colorTemperatureMireds: m, transitionTime: 0, optionsMask: 0, optionsOverride: 0 });
        const kelvin = Math.round(1_000_000 / m);
        ok({ message: `Température ${kelvin} K (${m} Mireds).` });
    } catch(e) { fail(`ColorTemp : ${e.message || e}`); }
}

// ── Delete / decommission ─────────────────────────────────────────────────────
// Removes a device from the id_map.  If no other entry in id_map shares the
// same Matter internal ID, the ClientNode storage is also erased and the node
// is closed (it will stop advertising our fabric).
// NOTE: we do NOT send RemoveFabric to the device over Matter — the device keeps
// the fabric entry but can be recommissioned to this or another controller freely.
// Python is responsible for removing the entry from devices.json.
async function cmdDeleteNode({ node_id }) {
    try {
        const idMap = loadIdMap();
        const mId   = idMap[node_id];

        if (mId) {
            // Check if any other node_id references the same Matter internal ID
            const others = Object.entries(idMap)
                .filter(([k, v]) => v === mId && parseInt(k) !== node_id);

            if (others.length === 0) {
                // Sole reference — erase Matter node storage and close it
                const clientNode = serverNode.nodes.get(mId);
                if (clientNode) {
                    try {
                        await clientNode.delete();
                        process.stderr.write(`[bridge] ClientNode ${mId} deleted\n`);
                    } catch(e) {
                        process.stderr.write(`[bridge] clientNode.delete error (ignored): ${e.message}\n`);
                    }
                }
            }

            delete idMap[node_id];
            saveIdMap(idMap);
        }

        ok({ message: `Nœud ${node_id} supprimé.` });
    } catch(e) { fail(`Delete : ${e.message || e}`); }
}

// ── Main loop ─────────────────────────────────────────────────────────────────
async function main() {
    try { await initMatter(); }
    catch(e) { fail(`Init matter.js : ${e.message || e}`); process.exit(1); }

    const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });

    rl.on("line", async line => {
        line = line.trim(); if (!line) return;
        let req;
        try { req = JSON.parse(line); } catch { fail("JSON invalide"); return; }
        switch (req.cmd) {
            case "ping":       await cmdPing();           break;
            case "commission": await cmdCommission(req);  break;
            case "on_off":      await cmdOnOff(req);        break;
            case "brightness":  await cmdBrightness(req);   break;
            case "color":       await cmdColor(req);        break;
            case "color_temp":  await cmdColorTemp(req);    break;
            case "delete_node": await cmdDeleteNode(req);   break;
            default:            fail(`Commande inconnue: ${req.cmd}`);
        }
    });

    rl.on("close", async () => {
        await serverNode?.cancel?.();
        process.exit(0);
    });
}

main().catch(e => { fail(`Fatal: ${e.message || e}`); process.exit(1); });
