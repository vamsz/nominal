//! REDline edge agent — runs at the range / on the vehicle.
//!
//! * captures: watches a folder for finished recordings, and/or records MAVLink UDP into `.tlog` files
//! * stores: everything lands in a local outbox first (store-and-forward), so a dead link loses nothing
//! * syncs: when the API answers, files go up in SHA-256-checked chunks; an interrupted upload resumes from the
//!   chunks already on the server; optional bandwidth cap for thin range links
//! * identity: an Ed25519 key generated on first run; every request is signed (register the public key once)
//!
//!   redline-edge id   --store DIR
//!   redline-edge run  --api URL --store DIR [--watch DIR] [--udp 0.0.0.0:14550] [--rotate 300]
//!                     [--max-kbps 512] [--chunk-kib 1024] [--interval 10] [--once]

use base64::Engine;
use ed25519_dalek::{Signer, SigningKey};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{Read, Seek, SeekFrom, Write};
use std::net::UdpSocket;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

fn log(event: &str, detail: serde_json::Value) {
    println!("{}", serde_json::json!({"ts": now_s(), "event": event, "detail": detail}));
}

fn now_s() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs()
}

// ---------- identity ----------

fn load_or_create_key(store: &Path) -> SigningKey {
    let p = store.join("device.key");
    if let Ok(h) = fs::read_to_string(&p) {
        if let Ok(b) = hex::decode(h.trim()) {
            if let Ok(arr) = <[u8; 32]>::try_from(b.as_slice()) {
                return SigningKey::from_bytes(&arr);
            }
        }
    }
    let mut seed = [0u8; 32];
    getrandom::getrandom(&mut seed).expect("OS random");
    fs::create_dir_all(store).unwrap();
    fs::write(&p, hex::encode(seed)).expect("write device key");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&p, fs::Permissions::from_mode(0o600));
    }
    SigningKey::from_bytes(&seed)
}

fn device_id(key: &SigningKey) -> String {
    hex::encode(&Sha256::digest(key.verifying_key().as_bytes())[..8])
}

/// The exact string the API verifies: METHOD \n PATH \n TS \n sha256(body).
fn signing_string(method: &str, path: &str, ts: u64, body: &[u8]) -> String {
    format!("{}\n{}\n{}\n{}", method.to_uppercase(), path, ts, hex::encode(Sha256::digest(body)))
}

// ---------- API client ----------

struct Api {
    base: String, // e.g. http://range-server:3000/api
    path_prefix: String,
    key: SigningKey,
    did: String,
    http: ureq::Agent,
}

impl Api {
    fn new(base: &str, key: SigningKey) -> Api {
        let base = base.trim_end_matches('/').to_string();
        let after_scheme = base.splitn(2, "://").nth(1).unwrap_or(&base);
        let path_prefix = after_scheme.find('/').map(|i| after_scheme[i..].to_string()).unwrap_or_default();
        let did = device_id(&key);
        let http = ureq::AgentBuilder::new().timeout_connect(Duration::from_secs(10)).timeout(Duration::from_secs(120)).build();
        Api { base, path_prefix, key, did, http }
    }

    fn call(&self, method: &str, path: &str, body: &[u8], extra: &[(&str, String)]) -> Result<serde_json::Value, String> {
        let ts = now_s();
        let sig = self.key.sign(signing_string(method, &format!("{}{}", self.path_prefix, path), ts, body).as_bytes());
        let mut req = self.http.request(method, &format!("{}{}", self.base, path))
            .set("x-device", &self.did)
            .set("x-timestamp", &ts.to_string())
            .set("x-signature", &base64::engine::general_purpose::STANDARD.encode(sig.to_bytes()));
        if body.first() == Some(&b'{') {
            req = req.set("content-type", "application/json");
        }
        for (k, v) in extra {
            req = req.set(k, v);
        }
        let res = if body.is_empty() && method == "GET" { req.call() } else { req.send_bytes(body) };
        match res {
            Ok(r) => r.into_json::<serde_json::Value>().map_err(|e| e.to_string()),
            Err(ureq::Error::Status(code, r)) => Err(format!("HTTP {}: {}", code, r.into_string().unwrap_or_default())),
            Err(e) => Err(format!("link: {}", e)),
        }
    }
}

// ---------- bandwidth cap ----------

/// Sleep needed so `sent` bytes since `start` stay under `kbps` kilobits per second (0 = no cap).
fn throttle_delay(sent: u64, elapsed: Duration, kbps: u64) -> Duration {
    if kbps == 0 {
        return Duration::ZERO;
    }
    let allowed = Duration::from_secs_f64(sent as f64 * 8.0 / (kbps as f64 * 1000.0));
    allowed.saturating_sub(elapsed)
}

// ---------- capture: folder watch ----------

/// Files whose size + mtime did not change since the previous scan (the recorder finished writing them).
fn stable_files(dir: &Path, seen: &mut HashMap<PathBuf, (u64, u64)>, settle_s: u64) -> Vec<PathBuf> {
    let mut out = vec![];
    let mut stack = vec![dir.to_path_buf()];
    while let Some(d) = stack.pop() {
        let Ok(rd) = fs::read_dir(&d) else { continue };
        for e in rd.flatten() {
            let p = e.path();
            let Ok(m) = e.metadata() else { continue };
            if m.is_dir() {
                stack.push(p);
                continue;
            }
            let mtime = m.modified().ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_secs()).unwrap_or(0);
            let sig = (m.len(), mtime);
            let old_enough = now_s().saturating_sub(mtime) >= settle_s;
            if seen.get(&p) == Some(&sig) || (settle_s > 0 && old_enough) {
                out.push(p.clone());
            }
            seen.insert(p, sig);
        }
    }
    out
}

fn spool(src: &Path, store: &Path, done: &mut HashMap<String, bool>) -> std::io::Result<()> {
    let m = fs::metadata(src)?;
    let id = format!("{}|{}|{:?}", src.display(), m.len(), m.modified()?);
    if done.contains_key(&id) || m.len() == 0 {
        return Ok(());
    }
    let name = src.file_name().unwrap().to_string_lossy().to_string();
    let dest = store.join("outbox").join(format!("{}_{}", now_s(), name));
    fs::copy(src, &dest)?;
    done.insert(id, true);
    fs::write(store.join("spooled.json"), serde_json::to_vec(&done.keys().collect::<Vec<_>>())?)?;
    log("spooled", serde_json::json!({"file": name, "bytes": m.len()}));
    Ok(())
}

// ---------- capture: MAVLink UDP → .tlog ----------

/// One tlog record: 8-byte big-endian µs UNIX timestamp, then the datagram as received.
fn tlog_record(t_us: u64, datagram: &[u8]) -> Vec<u8> {
    let mut v = t_us.to_be_bytes().to_vec();
    v.extend_from_slice(datagram);
    v
}

fn udp_capture(addr: String, store: PathBuf, rotate_s: u64) {
    let sock = UdpSocket::bind(&addr).expect("bind UDP");
    sock.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
    log("udp_listening", serde_json::json!({"addr": addr}));
    let mut buf = [0u8; 65536];
    let mut cur: Option<(PathBuf, fs::File, Instant)> = None;
    loop {
        let got = sock.recv_from(&mut buf).ok();
        if let Some((n, _)) = got {
            if cur.is_none() {
                let p = store.join("capture").join(format!("mavlink_{}.tlog", now_s()));
                cur = Some((p.clone(), fs::File::create(&p).expect("capture file"), Instant::now()));
            }
            let t_us = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_micros() as u64;
            cur.as_mut().unwrap().1.write_all(&tlog_record(t_us, &buf[..n])).ok();
        }
        let due = cur.as_ref().map(|c| c.2.elapsed() >= Duration::from_secs(rotate_s)).unwrap_or(false);
        if due {
            let (p, f, _) = cur.take().unwrap();
            drop(f);
            let dest = store.join("outbox").join(p.file_name().unwrap());
            fs::rename(&p, &dest).ok();
            log("tlog_rotated", serde_json::json!({"file": dest.file_name().unwrap().to_string_lossy()}));
        }
    }
}

// ---------- sync ----------

fn sha256_file(p: &Path) -> std::io::Result<String> {
    let mut f = fs::File::open(p)?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = f.read(&mut buf)?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    Ok(hex::encode(h.finalize()))
}

fn upload(api: &Api, p: &Path, chunk: u64, kbps: u64) -> Result<String, String> {
    let size = fs::metadata(p).map_err(|e| e.to_string())?.len();
    let sha = sha256_file(p).map_err(|e| e.to_string())?;
    let name = p.file_name().unwrap().to_string_lossy();
    let name = name.splitn(2, '_').nth(1).unwrap_or(&name); // drop the spool timestamp
    let meta = serde_json::json!({"filename": name, "size": size, "sha256": sha, "chunk_size": chunk});
    let up = api.call("POST", "/edge/uploads", meta.to_string().as_bytes(), &[])?;
    if up["status"] == "complete" {
        return Ok(up["run_id"].as_str().unwrap_or("").to_string());
    }
    let uid = up["upload_id"].as_str().ok_or("no upload id")?.to_string();
    let have: Vec<u64> = up["received"].as_array().map(|a| a.iter().filter_map(|x| x.as_u64()).collect()).unwrap_or_default();
    let chunks = size.div_ceil(chunk);
    let mut f = fs::File::open(p).map_err(|e| e.to_string())?;
    let (start, mut sent) = (Instant::now(), 0u64);
    for n in 0..chunks {
        if have.contains(&n) {
            continue; // resumed: already on the server
        }
        let len = chunk.min(size - n * chunk) as usize;
        let mut part = vec![0u8; len];
        f.seek(SeekFrom::Start(n * chunk)).map_err(|e| e.to_string())?;
        f.read_exact(&mut part).map_err(|e| e.to_string())?;
        let digest = hex::encode(Sha256::digest(&part));
        api.call("PUT", &format!("/edge/uploads/{}/chunks/{}", uid, n), &part, &[("x-chunk-sha256", digest)])?;
        sent += len as u64;
        std::thread::sleep(throttle_delay(sent, start.elapsed(), kbps));
        log("chunk", serde_json::json!({"file": name, "chunk": n + 1, "of": chunks}));
    }
    let done = api.call("POST", &format!("/edge/uploads/{}/complete", uid), b"", &[])?;
    Ok(done["run_id"].as_str().unwrap_or("").to_string())
}

fn sync_pass(api: &Api, store: &Path, chunk: u64, kbps: u64) -> usize {
    if let Err(e) = api.call("GET", "/edge/ping", b"", &[]) {
        log("offline", serde_json::json!({"reason": e}));
        return 0;
    }
    let mut files: Vec<PathBuf> = fs::read_dir(store.join("outbox")).map(|r| r.flatten().map(|e| e.path()).collect()).unwrap_or_default();
    files.sort();
    let mut ok = 0;
    for p in files {
        match upload(api, &p, chunk, kbps) {
            Ok(run) => {
                let dest = store.join("sent").join(p.file_name().unwrap());
                fs::rename(&p, &dest).ok();
                log("synced", serde_json::json!({"file": p.file_name().unwrap().to_string_lossy(), "run_id": run}));
                ok += 1;
            }
            Err(e) => {
                log("sync_failed", serde_json::json!({"file": p.file_name().unwrap().to_string_lossy(), "error": e}));
                break; // link trouble: keep everything, retry on the next pass
            }
        }
    }
    ok
}

// ---------- CLI ----------

fn arg(args: &[String], name: &str) -> Option<String> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let store = PathBuf::from(arg(&args, "--store").unwrap_or_else(|| "./redline-store".into()));
    for d in ["outbox", "sent", "capture"] {
        fs::create_dir_all(store.join(d)).expect("create store");
    }
    let key = load_or_create_key(&store);
    match args.get(1).map(String::as_str) {
        Some("id") => {
            println!("{}", serde_json::json!({"device_id": device_id(&key), "public_key": hex::encode(key.verifying_key().as_bytes())}));
        }
        Some("run") => {
            let api = Api::new(&arg(&args, "--api").expect("--api URL"), key);
            let kbps: u64 = arg(&args, "--max-kbps").and_then(|v| v.parse().ok()).unwrap_or(0);
            let chunk: u64 = arg(&args, "--chunk-kib").and_then(|v| v.parse().ok()).unwrap_or(1024) * 1024;
            let interval: u64 = arg(&args, "--interval").and_then(|v| v.parse().ok()).unwrap_or(10);
            let once = args.iter().any(|a| a == "--once");
            if let Some(addr) = arg(&args, "--udp") {
                let (s, r) = (store.clone(), arg(&args, "--rotate").and_then(|v| v.parse().ok()).unwrap_or(300));
                std::thread::spawn(move || udp_capture(addr, s, r));
            }
            let watch = arg(&args, "--watch").map(PathBuf::from);
            let mut seen = HashMap::new();
            let mut spooled: HashMap<String, bool> = fs::read(store.join("spooled.json")).ok()
                .and_then(|b| serde_json::from_slice::<Vec<String>>(&b).ok())
                .map(|v| v.into_iter().map(|k| (k, true)).collect()).unwrap_or_default();
            log("start", serde_json::json!({"device_id": api.did, "api": api.base, "max_kbps": kbps}));
            loop {
                if let Some(w) = &watch {
                    for p in stable_files(w, &mut seen, if once { 2 } else { 0 }) {
                        if let Err(e) = spool(&p, &store, &mut spooled) {
                            log("spool_failed", serde_json::json!({"file": p.display().to_string(), "error": e.to_string()}));
                        }
                    }
                }
                sync_pass(&api, &store, chunk, kbps);
                if once {
                    break;
                }
                std::thread::sleep(Duration::from_secs(interval));
            }
        }
        _ => eprintln!("usage: redline-edge id --store DIR | run --api URL --store DIR [--watch DIR] [--udp ADDR] [--rotate S] [--max-kbps N] [--chunk-kib N] [--interval S] [--once]"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signing_string_matches_the_api() {
        // same layout as api/app/edge.py signing_string: METHOD\nPATH\nTS\nsha256(body)
        assert_eq!(signing_string("get", "/api/edge/ping", 1700000000, b""),
                   "GET\n/api/edge/ping\n1700000000\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    }

    #[test]
    fn device_id_is_sha256_of_the_public_key() {
        let k = SigningKey::from_bytes(&[7u8; 32]);
        assert_eq!(device_id(&k), hex::encode(&Sha256::digest(k.verifying_key().as_bytes())[..8]));
        assert_eq!(device_id(&k).len(), 16);
    }

    #[test]
    fn bandwidth_cap() {
        // 64 kB at 512 kbit/s takes 1 s: after 0.25 s of sending, wait 0.75 s
        let d = throttle_delay(64_000, Duration::from_millis(250), 512);
        assert!((d.as_secs_f64() - 0.75).abs() < 1e-6);
        assert_eq!(throttle_delay(64_000, Duration::from_secs(5), 512), Duration::ZERO);
        assert_eq!(throttle_delay(1 << 30, Duration::ZERO, 0), Duration::ZERO);
    }

    #[test]
    fn udp_capture_writes_real_mavlink_as_tlog() {
        // replay the first datagrams of a real ArduSub tlog (rust-mavlink test data) over UDP into the capture
        let real = fs::read(concat!(env!("CARGO_MANIFEST_DIR"), "/../testdata/real/ardusub_bench.tlog")).unwrap();
        let mut pkts = vec![];
        let mut i = 0;
        while i + 8 + 2 < real.len() && pkts.len() < 25 {
            let (stx, len) = (real[i + 8], real[i + 9] as usize);
            let n = if stx == 0xFE { 8 + len } else { 12 + len + if real[i + 10] & 1 != 0 { 13 } else { 0 } };
            pkts.push(real[i + 8..i + 8 + n].to_vec());
            i += 8 + n;
        }
        let dir = std::env::temp_dir().join(format!("redline-edge-test-{}", now_s()));
        for d in ["outbox", "capture"] {
            fs::create_dir_all(dir.join(d)).unwrap();
        }
        let port = UdpSocket::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
        let (s, addr) = (dir.clone(), format!("127.0.0.1:{}", port));
        std::thread::spawn(move || udp_capture(addr, s, 2));
        std::thread::sleep(Duration::from_millis(300));
        let tx = UdpSocket::bind("127.0.0.1:0").unwrap();
        for p in &pkts {
            tx.send_to(p, format!("127.0.0.1:{}", port)).unwrap();
        }
        std::thread::sleep(Duration::from_millis(3500)); // past the 2 s rotation
        let f = fs::read_dir(dir.join("outbox")).unwrap().flatten().next().expect("rotated tlog").path();
        let b = fs::read(f).unwrap();
        let (mut j, mut got) = (0, vec![]);
        while j < b.len() {
            let p = &pkts[got.len()];
            assert_eq!(&b[j + 8..j + 8 + p.len()], p.as_slice());
            got.push(());
            j += 8 + p.len();
        }
        assert_eq!(got.len(), pkts.len());
    }
}
