# MatterCtrlr — CLAUDE.md

## Project overview

A local web app to control LEDVANCE Smart+ Matter light bulbs from a Windows PC.
The UI is served by Flask (`app.py`) and the actual Matter protocol work is done by a persistent Node.js subprocess (`matter_bridge.js`) that wraps the **matter.js v0.11** SDK.

The user's bulb is on **Wi-Fi** (192.168.1.145). The PC is on **Ethernet** (same 192.168.1.x/24 subnet). They are bridged at Layer 2 by the home router/AP.

---

## Stack

| Layer | Tech |
|---|---|
| UI | Flask + `templates/index.html` (served on `http://localhost:5000`) |
| Python backend | `app.py` (Flask routes) → `matter_controller.py` (subprocess manager) |
| Node.js bridge | `matter_bridge.js` (ESM, matter.js v0.11) |
| Matter SDK | `@matter/nodejs`, `@matter/node`, `@matter/types`, `@matter/general` |
| Launcher | `run.bat` — creates `.venv`, runs `npm install` if needed, starts `app.py` |

**Python deps:** `flask`, `zeroconf` (see `requirements.txt`)
**Node deps:** `@matter/nodejs ^0.11`, `@matter/main ^0.11` (see `package.json`, ESM `"type":"module"`)

There is also a legacy `main.py` (Flet desktop app) that is no longer the primary entry point — `app.py` (Flask) is the current one.

---

## File map

```
matter_bridge.js        Node.js bridge — JSON-over-stdin/stdout protocol
matter_scanner.mjs      Standalone mDNS scanner (spawned as child process)
matter_controller.py    Python — manages the Node.js subprocess, public API
app.py                  Flask server — REST API + serves templates/index.html
main.py                 (legacy) Flet desktop UI, unused
templates/index.html    Web UI
devices.json            Persisted device list (written by bridge, read by Python)
matter-storage/         matter.js fabric storage + id_map.json
run.bat                 One-click launcher (creates venv, npm install, starts Flask)
check_mdns.ps1          Debug tool — listens for mDNS and dumps Matter packets
```

---

## JSON protocol (stdin/stdout)

Python sends one JSON line → Node.js replies one JSON line.

| Command | Payload | Reply |
|---|---|---|
| `ping` | `{}` | `{ok:true, message:"pong"}` |
| `commission` | `{name, pairing_code}` | `{ok:true, node_id, message}` |
| `on_off` | `{node_id, on:bool}` | `{ok:true, message}` |
| `brightness` | `{node_id, value:1-100}` | `{ok:true, message}` |
| `color` | `{node_id, hue:0-360, sat:0-100}` | `{ok:true, message}` |
| `color_temp` | `{node_id, mireds:154-370}` | `{ok:true, message}` |
| `delete_node` | `{node_id}` | `{ok:true, message}` |

All errors return `{ok:false, error:"..."}`.
All matter.js logs are redirected to **stderr** so stdout stays clean for the JSON protocol.

---

## Cluster command API (critical — do NOT use `ep.act()`)

After commissioning, device commands must use `InteractionClient + ClusterClient`:

```js
// 1. Look up the ClientNode, get its PeerAddress from commissioning state
// 2. PeerSet.initializeInteractionClient(peerAddress) — reuses/opens CASE session
// 3. ClusterClient(clusterDef, EndpointNumber(1), ic) — typed command proxy
// 4. Call commands directly: cluster.on({}), cluster.moveToLevelWithOnOff({...})
```

`ep.act()` only touches local behavior state; it does NOT send anything to the device.

`@matter/types` cluster namespaces are NOT re-exported from the main package — import directly from `dist/esm/clusters/*.js` via `pathToFileURL`. Use `ColorControl.Complete` and `LevelControl.Complete` (base `Cluster` has no commands for color/level).

**Brightness:** use `moveToLevelWithOnOff` (not `moveToLevel`). `moveToLevel` respects the `LevelControl.Options.ExecuteIfOff` flag, which defaults to 0 on LEDVANCE bulbs. On a secondary Matter fabric over ZigBee, the Matter cluster's on/off state diverges from the physical state, causing `moveToLevel` to be silently dropped. `moveToLevelWithOnOff` bypasses this check.

**Color temperature:** `moveToColorTemperature({ colorTemperatureMireds: m, transitionTime: 0, ... })`. LEDVANCE Smart+ range: 154 Mireds (6500 K, cool) – 370 Mireds (2700 K, warm).

---

## Commissioning flow

The user gets an 11-digit pairing code (format `XXXX-XXX-XXXX`) from the Smart+ app via **"Ajouter l'appareil Matter à un fabric différent"** (Enhanced Commissioning Window / ECW, CM=2 mode). This gives a ~5-minute window.

1. `matter_scanner.mjs` is spawned as a **child process** to scan mDNS for `_matterc._udp.local` (up to 20 s). It captures the device's `instanceId` (16-char hex) and source `ip`.
2. **If IP found (normal path):** a `ClientNode` is created via `ClientNodeFactory` with `commissioning.addresses = [{ type:"udp", ip, port:5540 }]` pre-set, added to `serverNode.nodes`, then `clientNode.commission({ passcode })` is called. This bypasses matter.js's mDNS scanner entirely — the TCP/IP connection goes straight to the device's IP.
3. **If scan fails (fallback):** `serverNode.nodes.commission({ passcode, timeoutSeconds:150 })` is called and matter.js's scanner handles discovery the normal way.
4. After commissioning, the matter.js internal node ID is saved to `matter-storage/id_map.json` (maps our sequential `node_id` → matter.js string ID).
5. Device metadata is appended to `devices.json`.

`ClientNodeFactory` is loaded lazily via `pathToFileURL(...)` to bypass `@matter/node`'s `package.json` exports map, which blocks deep imports.

---

## Reconnection after restart

After commissioning, the peer's IP is stored in `commissioning.addresses` in matter-storage. On restart, `PeerSet` loads peers via `NodePeerStore.loadPeers()` → populates `#peersByAddress` with the known IP. `initializeInteractionClient(peerAddress)` uses `discoveryType: 0 (None)` → `#getLastOperationalAddress` → stored IP. No mDNS needed for reconnection; the device reconnects automatically on the first command.

`ControllerBehavior` must be eagerly initialized after `ServerNode.start()` (via `serverNode.act(a => a.load(ControllerBehavior))`) so the mDNS scanner is registered in `ScannerSet`. Without this, `PeerSet.#connectOrDiscoverNode` throws "Cannot discover device without mDNS scanner" even when a known IP exists.

---

## Device management (rename / delete)

- **Rename:** `POST /api/rename {node_id, name}` — updates `devices.json` only, no bridge call needed.
- **Delete:** `POST /api/delete {node_id}` → bridge `delete_node` command → if no other `id_map` entry shares the same Matter internal ID, calls `clientNode.delete()` (erases ClientNode storage, closes node) → Python removes entry from `devices.json`.
- `delete_node` does NOT send `RemoveFabric` to the device. The device retains the fabric entry but can be recommissioned freely.

---

## Critical Windows mDNS bug — and the fix

matter.js's mDNS scanner **does not receive multicast from Wi-Fi devices on Windows** when the PC is on Ethernet. Two bugs in `NodeJsNetwork` (from `@matter/nodejs`):

**Bug 1** — `getMembershipMulticastInterfaces` returns `[undefined]` for IPv4.
This makes `socket.addMembership("224.0.0.251", undefined)`, which joins only the OS-default interface (usually Ethernet, determined by routing table). Multicast arriving via Wi-Fi → Ethernet bridge may be missed.

**Bug 2 (the critical one)** — `getNetInterfaceZoneIpv6Internal` returns `undefined` on Windows for interfaces without a link-local IPv6 address (`fe80::…`). This causes `NodeJsUdpChannel.onData` to **silently drop every IPv4 mDNS packet** whose source IP maps to that interface, regardless of whether the socket actually received it.

**Fix applied in `matter_bridge.js`** (two monkey-patches on `NodeJsNetwork` static methods, applied *before* `ServerNode.create()`):

```js
// Bug 1: join ALL IPv4 interfaces, not just the default one
NodeJsNetwork.getMembershipMulticastInterfaces = (netInterface, ipv4) => {
    if (ipv4) return ["0.0.0.0"];
    return origFn(netInterface, ipv4);
};

// Bug 2: fall back to interface name so onData doesn't drop IPv4 packets
NodeJsNetwork.getNetInterfaceZoneIpv6Internal = (netInterface, netInterfaceInfos) => {
    return origFn(netInterface, netInterfaceInfos) ?? netInterface;
};
```

The **child-process scanner** (`matter_scanner.mjs`) exists as a belt-and-suspenders measure: it uses its own socket (no quota conflict with matter.js's sockets) and `addMembership("224.0.0.251", "0.0.0.0")` explicitly, which has proven reliable via `check_mdns.ps1`.

---

## Bug 3 — CommissioningClient schema uses TypeScript type "number"

`CommissioningClient.schema` (in `@matter/node`) has a `FieldElement` with `type: "number"` — a TypeScript type, not a valid Matter type. Crashes `CommissioningClient.initialize()` with "Cannot determine metatype for type 'number'" on the first `ClientNode` state write. Fixed by replacing the field with `type: "uint32"` at startup via dynamic import.

---

## Bug 4 — SubscriptionClient / InteractionServer instanceof check fails

`InteractionClient`'s constructor checks `exchangeProvider.getProtocolHandler(INTERACTION_PROTOCOL_ID) instanceof SubscriptionClient`, but `ServerNetworkRuntime` registers `TransactionalInteractionServer` (extends `InteractionServer`). Fix: add `SubscriptionClient` instance methods to `InteractionServer.prototype` (WeakMap-backed) and override `Symbol.hasInstance` on `SubscriptionClient`.

---

## Bug 5 — CASE Reconnect hangs (mDNS can't find WiFi device from Ethernet)

After `AddNOC`, `ControllerCommissioner` tries `discoverOperationalDevice()` via mDNS; times out on Windows. Four sub-fixes:
- **5a:** Patch `ControllerDiscovery.discoverOperationalDevice` to return known IP when `_pendingCommissionIp` is set.
- **5b:** Patch `NodePeerStore.createNodeStore` to return a stub `PeerDataStore()` (original throws during channel open).
- **5c:** Patch `PeerSet.prototype.connect` to add 5 s delay when `_pendingCommissionIp` is set (lets device commit NOC before CASE attempt).
- **5d:** Patch `SessionManager.findResumptionRecordByAddress` to return `undefined` during commissioning (suppresses stale CASE resumption record that causes `NO_SHARED_TRUST_ROOTS`).

---

## Bug 6 — matter-storage key mismatch causes NO_SHARED_TRUST_ROOTS

`certificates.rootKeyPair` and `root.operationalCredentials.fabrics[0].rootPublicKey` can diverge across runs (partial storage regeneration). The cert sent via `addTrustedRootCertificate` has the key from `rootCertBytes`, but CASE uses the fabric's root key stored in `FabricManager`. Fix: `checkStorageIntegrity()` is called in `initMatter()` — compares the two keys, wipes `matter-hub-controller/` if they differ.

---

## Bug 7 — FabricAuthority.createFabric() never persists the controller fabric

`FabricAuthority.createFabric()` calls `FabricManager.addFabric(fabric)` but never calls `persistFabrics()`. The controller fabric lives only in memory. On restart `FabricManager.#fabrics` is empty; `CommissioningClient` calls `FabricManager.for(fabricIndex)` → throws "Cannot access fabric for unknown index 1".

Two fixes:
- **7a:** Monkey-patch `FabricAuthority.prototype.createFabric` to call `await fabric.persist(false)` after creation, writing `fabrics.fabrics` to disk immediately.
- **7b:** `checkStorageIntegrity()` also detects the case where a `nodes.*.peerAddress` file exists but `fabrics.fabrics` is missing → wipes `matter-hub-controller/` so a clean recommission can happen.

---

## Node ID mapping

`devices.json` uses a sequential integer `node_id` (1, 2, 3…) chosen by us.
matter.js assigns its own string IDs internally and persists them in `matter-storage/`.
`matter-storage/id_map.json` bridges the two: `{ "2": "peer1" }`.

`getInteractionClient(myNodeId)` in `matter_bridge.js` looks up the internal ID, gets the `ClientNode`, reads `commissioning.state.peerAddress`, then calls `PeerSet.initializeInteractionClient(peerAddress)`.

---

## Debugging

- `app.log` — Python-side logging (DEBUG level, appended on each run)
- Bridge stderr → captured by `matter_controller.py`'s `_drain_stderr()` thread and emitted as `logging.debug("[bridge] …")` (visible in `app.log`)
- `check_mdns.ps1` — run in PowerShell while the commissioning window is open in Smart+; shows raw mDNS packet content. Proven to receive the bulb's packets (confirmed `192.168.1.145` advertises `_matterc._udp.local` with instance ID format `21F0E54B5D8F9A88`)
- `matter_scanner.mjs 5000` — run directly for a 5-second scan; exits with `{"found":false}` or `{"found":true, "instanceId":"...", "ip":"..."}`

---

## Known constraints

- The bulb (LEDVANCE Smart+) must already be paired to the Smart+ app. ECW (CM=2) is how you add it to a second fabric — it's NOT a factory-reset pairing. The bulb blinks 2-3 times briefly when ECW mode opens (vs. continuous slow flickers for factory-reset CM=1 mode).
- The 5-minute ECW window starts when the user taps "Generate new code" in Smart+. The pre-scanner + commissioning together take 20 s + up to 2.5 min, well within budget.
- Port 5353 is shared by many Windows processes. matter.js and matter_scanner.mjs both use `reuseAddr: true`. Running the scanner in a separate process avoids the within-process socket quota limit.
- Port 5541 is used by `ServerNode` (Matter controller port). No firewall rule is needed for private networks; ensure it's not blocked.
- Node.js ≥ 18 required. Detected automatically by `matter_controller.py`; missing Node.js shows an error badge in the UI.
