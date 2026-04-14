/**
 * matter_scanner.mjs — standalone mDNS scanner for Matter commissioning instances.
 *
 * Spawned as a child process by matter_bridge.js to avoid Windows socket-quota
 * limits (too many sockets on port 5353 inside the same Node.js process).
 *
 * Usage:  node matter_scanner.mjs [timeoutMs]
 *
 * Outputs exactly ONE JSON line to stdout, then exits:
 *   { "found": true,  "instanceId": "21F0E54B5D8F9A88", "ip": "192.168.1.145" }
 *   { "found": false }
 *
 * Exit code:  0 = found,  1 = not found / error
 */
import { createSocket } from "dgram";

const timeoutMs = parseInt(process.argv[2] ?? "20000", 10);

const sock = createSocket({ type: "udp4", reuseAddr: true });
let done = false;

const finish = (result) => {
    if (done) return;
    done = true;
    try { sock.close(); } catch (_) {}
    process.stdout.write(JSON.stringify(result) + "\n");
    process.exit(result.found ? 0 : 1);
};

sock.on("error", (e) => {
    process.stderr.write(`[scanner] socket error: ${e.message}\n`);
    finish({ found: false });
});

sock.bind(5353, "0.0.0.0", () => {
    // Join on 0.0.0.0 = all local IPv4 interfaces.
    // This is the key difference from matter.js which only joins the default interface.
    try {
        sock.addMembership("224.0.0.251", "0.0.0.0");
    } catch (e) {
        process.stderr.write(`[scanner] addMembership error: ${e.message}\n`);
    }

    // Build a mDNS PTR query for _matterc._udp.local
    const labels = ["_matterc", "_udp", "local"];
    const nameBufs = labels.map(l =>
        Buffer.concat([Buffer.from([l.length]), Buffer.from(l)])
    );
    nameBufs.push(Buffer.from([0]));          // null-terminate
    const qname  = Buffer.concat(nameBufs);
    const header = Buffer.alloc(12);
    header.writeUInt16BE(0, 0);               // transaction ID = 0
    header.writeUInt16BE(0, 2);               // flags: standard query
    header.writeUInt16BE(1, 4);               // QDCount = 1
    const suffix = Buffer.from([0x00, 0x0c, 0x00, 0x01]); // type PTR, class IN
    const query  = Buffer.concat([header, qname, suffix]);

    sock.send(query, 5353, "224.0.0.251");

    // Re-send every 3 s so we catch late responses
    const iv = setInterval(() => {
        if (!done) sock.send(query, 5353, "224.0.0.251");
    }, 3000);

    setTimeout(() => {
        clearInterval(iv);
        finish({ found: false });
    }, timeoutMs);
});

sock.on("message", (msg, rinfo) => {
    if (done) return;
    const latin = msg.toString("latin1");

    // Instance IDs are 16 hex chars advertised as a DNS label (length byte \x10 = 16).
    // They may be followed by:
    //   \x08_matterc  — uncompressed full label sequence
    //   \xc0          — DNS name-compression pointer (two-byte back-reference)
    const m = latin.match(/\x10([0-9A-Fa-f]{16})(?:\x08_matterc|\xc0)/);
    if (m) {
        const instanceId = m[1].toUpperCase();
        process.stderr.write(`[scanner] found instance ${instanceId} at ${rinfo.address}\n`);
        finish({ found: true, instanceId, ip: rinfo.address });
    }
});
