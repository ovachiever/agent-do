//! Read-only dispatch packing. The state rows carry the hash-checked
//! StewardSnapshot, never title guesses or a second classification engine.
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

fn rows<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v.get(key)
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or(&[])
}
fn text<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

/// Normalize component boundaries (including existing symlink ancestors),
/// so `src/../src/x` and `src/x` cannot be packed as independent edits.
fn path(root: &str, raw: &str) -> Option<PathBuf> {
    if raw.trim().is_empty() || raw.contains(['*', '?', '\0']) {
        return None;
    }
    let root = Path::new(root);
    let relative = if Path::new(raw).is_absolute() {
        Path::new(raw).strip_prefix(root).ok()?
    } else {
        Path::new(raw)
    };
    let mut out = root.to_path_buf();
    for component in relative.components() {
        match component {
            Component::ParentDir => {
                if out == root || !out.pop() {
                    return None;
                }
            }
            Component::CurDir => (),
            Component::Normal(part) => {
                // Framework route brackets are literal, including nested
                // optional catch-all segments. Never balance across a slash.
                let mut depth = 0usize;
                for ch in part.to_str()?.chars() {
                    match ch {
                        '[' => depth += 1,
                        ']' => depth = depth.checked_sub(1)?,
                        _ => (),
                    }
                }
                if depth != 0 {
                    return None;
                }
                out.push(part);
            }
            other => out.push(other),
        }
    }
    let mut out = resolve_ancestor(out)?;
    if !out.starts_with(resolve_ancestor(root.to_path_buf())?) {
        return None;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let git = root.join(".git");
        if let (Ok(upper), Ok(lower)) = (
            std::fs::metadata(git.join("HEAD")),
            std::fs::metadata(git.join("head")),
        ) {
            if upper.dev() == lower.dev() && upper.ino() == lower.ino() {
                out = PathBuf::from(out.to_string_lossy().to_lowercase());
            }
        }
    }
    Some(out)
}

fn resolve_ancestor(mut out: PathBuf) -> Option<PathBuf> {
    let mut ancestor = out.clone();
    let mut tail = Vec::new();
    while !ancestor.exists() {
        tail.push(ancestor.file_name()?.to_owned());
        if !ancestor.pop() {
            return None;
        }
    }
    if let Ok(real) = ancestor.canonicalize() {
        out = real;
        for part in tail.iter().rev() {
            out.push(part);
        }
    }
    Some(out)
}
fn overlaps(a: &Path, b: &Path) -> bool {
    a.starts_with(b) || b.starts_with(a)
}

fn footprint(row: &Value) -> Option<Vec<PathBuf>> {
    let fp = &row["steward"]["footprint"];
    let own = rows(fp, "paths");
    if own.is_empty() && row["steward"]["work_kind"] != "live_run" {
        return None;
    }
    let root = text(row, "board_root");
    let own: Vec<PathBuf> = own
        .iter()
        .map(|p| path(root, p.as_str()?))
        .collect::<Option<_>>()?;
    // A catalog may name `tests` beside its exact test files. Only that
    // redundant broad test root is discarded; a lone directory and every
    // shared surface still reserve the entire subtree.
    let mut paths: Vec<_> = own
        .iter()
        .filter(|p| {
            let test_root = p
                .file_name()
                .and_then(|s| s.to_str())
                .is_some_and(|s| matches!(s, "test" | "tests" | "Tests" | "__tests__"));
            !(test_root && own.iter().any(|q| q != *p && q.starts_with(p)))
        })
        .cloned()
        .collect();
    for p in rows(fp, "shared_surfaces") {
        paths.push(path(root, p.as_str()?)?);
    }
    Some(paths)
}

fn wave(number: usize) -> Value {
    json!({"number": number, "active": [], "launchable_builders": [],
        "circuit_groups": [], "folded_maintenance": [], "folded_verify_and_specs": [],
        "folded_checks": [], "waiting": [], "completed": []})
}
fn push(wave: &mut Value, section: &str, mut row: Value, reason: &str) {
    if !reason.is_empty() {
        row["dispatch_reason"] = reason.into();
    }
    wave[section].as_array_mut().unwrap().push(row);
}

/// Extract canonical `mn-xxxxxx` item tokens bounded by non-alphanumerics.
pub(crate) fn manna_ids_in_text(raw: &str) -> Vec<&str> {
    let bytes = raw.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i + 9 <= bytes.len() {
        let prev_ok = i == 0 || !bytes[i - 1].is_ascii_alphanumeric();
        if prev_ok
            && bytes[i] == b'm'
            && bytes[i + 1] == b'n'
            && bytes[i + 2] == b'-'
            && bytes[i + 3..i + 9]
                .iter()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
            && (i + 9 == bytes.len() || !bytes[i + 9].is_ascii_alphanumeric())
        {
            out.push(&raw[i..i + 9]);
            i += 9;
        } else {
            i += 1;
        }
    }
    out
}

fn identity_hex(raw: &str) -> String {
    let lower = raw.trim().to_ascii_lowercase();
    let tail = lower.rsplit('-').next().unwrap_or(&lower);
    if !tail.is_empty() && tail.bytes().all(|b| b.is_ascii_hexdigit()) {
        tail.to_string()
    } else {
        lower
    }
}

fn identities_match(left: &str, right: &str) -> bool {
    let a = identity_hex(left);
    let b = identity_hex(right);
    !a.is_empty() && !b.is_empty() && (a.starts_with(&b) || b.starts_with(&a))
}

fn priority_cmp(a: &Value, b: &Value) -> std::cmp::Ordering {
    let order = |row: &Value| row.get("order").and_then(Value::as_u64);
    let priority = |row: &Value| match text(&row["steward"], "priority") {
        "p0" => 0,
        "p1" => 1,
        "p2" => 2,
        "p3" => 3,
        _ => 4,
    };
    // Option's natural order puts None first; the presence key reverses that.
    order(a)
        .is_none()
        .cmp(&order(b).is_none())
        .then_with(|| order(a).cmp(&order(b)))
        .then_with(|| priority(a).cmp(&priority(b)))
        .then_with(|| text(b, "updated_at").cmp(text(a, "updated_at")))
        .then_with(|| text(a, "board_root").cmp(text(b, "board_root")))
        .then_with(|| text(a, "id").cmp(text(b, "id")))
}

/// Schedule the active campaign before classifying availability. Dependencies
/// set a floor even while they are unfinished; completion never erases a stage.
fn campaign(
    mut all: Vec<Value>,
    missing_blockers: &HashSet<(String, String)>,
) -> (Vec<(usize, Value)>, Vec<Value>) {
    all.sort_by(priority_cmp);
    let by_key: HashMap<_, _> = all
        .iter()
        .enumerate()
        .map(|(i, r)| ((text(r, "board_root"), text(r, "id")), i))
        .collect();
    let mut by_uri: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, r) in all.iter().enumerate() {
        by_uri
            .entry(format!("manna://{}/{}", text(r, "board_id"), text(r, "id")))
            .or_default()
            .push(i);
    }
    let mut deps = vec![Vec::new(); all.len()];
    for (i, row) in all.iter().enumerate() {
        for id in rows(row, "blocked_by").iter().filter_map(Value::as_str) {
            if let Some(&j) = by_key.get(&(text(row, "board_root"), id)) {
                deps[i].push(j);
            }
            // A dependency on a container track includes its member stages.
            for (j, member) in all.iter().enumerate() {
                if member["board_root"] == row["board_root"] && text(member, "track") == id {
                    deps[i].push(j);
                }
            }
        }
        for relation in rows(row, "relations")
            .iter()
            .filter(|r| r["kind"] == "depends_on")
        {
            if let Some(found) = by_uri.get(text(relation, "to")) {
                if found.len() == 1 {
                    deps[i].push(found[0]);
                }
            }
            for (j, member) in all.iter().enumerate() {
                if !text(member, "track").is_empty()
                    && text(relation, "to")
                        == format!(
                            "manna://{}/{}",
                            text(member, "board_id"),
                            text(member, "track")
                        )
                {
                    deps[i].push(j);
                }
            }
        }
        deps[i].sort_unstable();
        deps[i].dedup();
    }
    let open: HashSet<usize> = all
        .iter()
        .enumerate()
        .filter(|(_, r)| r["status"] != "done")
        .map(|(i, _)| i)
        .collect();
    let mut included = open.clone();
    for (i, row) in all.iter().enumerate() {
        if row["wave_epoch_active"] == true
            && open.iter().any(|&j| {
                let other = &all[j];
                other["board_root"] == row["board_root"]
                    && (text(row, "track").is_empty() || row["track"] == other["track"])
            })
        {
            included.insert(i);
        }
    }
    let mut pending: Vec<_> = included.iter().copied().collect();
    while let Some(i) = pending.pop() {
        for &j in &deps[i] {
            if included.insert(j) {
                pending.push(j);
            }
        }
    }
    let mut assigned = HashMap::<usize, usize>::new();
    let mut occupied: Vec<Vec<PathBuf>> = Vec::new();
    let mut scheduled = Vec::new();
    while assigned.len() < included.len() {
        let ready = (0..all.len())
            .filter(|i| {
                included.contains(i)
                    && !assigned.contains_key(i)
                    && deps[*i].iter().all(|j| assigned.contains_key(j))
            })
            .min_by_key(|i| {
                (
                    deps[*i]
                        .iter()
                        .map(|j| assigned[j] + 1)
                        .max()
                        .unwrap_or(0)
                        .max(all[*i]["persisted_wave"].as_u64().unwrap_or(1) as usize - 1),
                    all[*i]["persisted_wave"].is_null(),
                    *i,
                )
            });
        let Some(i) = ready else {
            // Cycles and their downstream rows cannot launch. Do not attempt
            // unbounded floor relaxation on a graph with no topological order.
            for i in 0..all.len() {
                if included.contains(&i) && !assigned.contains_key(&i) {
                    let mut row = all[i].clone();
                    row["wave_cycle"] = true.into();
                    let n = row["persisted_wave"].as_u64().unwrap_or(1) as usize - 1;
                    assigned.insert(i, n);
                    scheduled.push((n, row));
                }
            }
            break;
        };
        let row = &all[i];
        let floor = deps[i]
            .iter()
            .map(|j| assigned[j] + 1)
            .max()
            .unwrap_or(0)
            .max(row["persisted_wave"].as_u64().unwrap_or(1) as usize - 1);
        let pack = row["status"] == "done"
            || row["status"] == "in_progress"
            || (row["steward"]["fresh"] == true
                && row["steward"]["work_kind"] == "build"
                && row["steward"]["readiness"] == "ready");
        let unknown_dependency = rows(row, "blocked_by")
            .iter()
            .filter_map(Value::as_str)
            .any(|id| {
                !by_key.contains_key(&(text(row, "board_root"), id))
                    && !all
                        .iter()
                        .any(|r| r["board_root"] == row["board_root"] && text(r, "track") == id)
            });
        let suspect = missing_blockers.contains(&(
            text(row, "board_root").to_string(),
            text(row, "id").to_string(),
        ));
        let paths = if pack && !unknown_dependency && !suspect {
            footprint(row).unwrap_or_default()
        } else {
            Vec::new()
        };
        let mut n = floor;
        while occupied
            .get(n)
            .is_some_and(|taken| paths.iter().any(|p| taken.iter().any(|q| overlaps(p, q))))
        {
            n += 1;
        }
        occupied.resize_with(occupied.len().max(n + 1), Vec::new);
        for taken in occupied.iter_mut().take(n + 1) {
            taken.extend(paths.iter().cloned());
        }
        assigned.insert(i, n);
        scheduled.push((n, row.clone()));
    }
    let historical = all
        .into_iter()
        .enumerate()
        .filter(|(i, _)| !included.contains(i))
        .map(|(_, r)| r)
        .collect();
    (scheduled, historical)
}

fn current_wave(waves: &[Value]) -> Value {
    waves
        .iter()
        .find(|w| {
            SECTIONS
                .iter()
                .any(|s| *s != "completed" && !rows(w, s).is_empty())
        })
        .map(|w| w["number"].clone())
        .unwrap_or(Value::Null)
}

/// Re-read before dispatching: wave placement is durable, availability is live.
pub fn derive(states: &[Value]) -> Value {
    let mut all = Vec::new();
    let mut targets: HashMap<String, Vec<&Value>> = HashMap::new();
    let mut live_paths = Vec::new();
    let mut unknown_roots = Vec::new();
    let mut missing_blockers = HashSet::new();
    for state in states {
        let root = text(state, "root");
        let board_id = text(&state["board"], "board_id");
        if state["coord"]["observed"] != true
            || state["federation"]
                .get("error")
                .is_some_and(|e| !e.is_null())
        {
            unknown_roots.push(root.to_string());
        }
        let mut done_ids: HashSet<&str> = HashSet::new();
        let mut in_progress_owners: Vec<&str> = Vec::new();
        for row in rows(state, "all") {
            let id = text(row, "id");
            if !board_id.is_empty() {
                targets
                    .entry(format!("manna://{board_id}/{id}"))
                    .or_default()
                    .push(row);
            }
            let claimed_by = text(row, "claimed_by");
            if row["status"] == "done" && !id.is_empty() {
                done_ids.insert(id);
            }
            if row["status"] == "in_progress" && !claimed_by.is_empty() {
                in_progress_owners.push(claimed_by);
            }
            let mut row = row.clone();
            row["board_root"] = root.into();
            row["board_id"] = state["board"]["board_id"].clone();
            let history = &state["wave_history"];
            let stamp = &history["assignments"][id];
            if let Some(n) = stamp["wave"].as_u64().filter(|n| *n > 0) {
                row["persisted_wave"] = n.into();
                row["wave_epoch_active"] =
                    (stamp["campaign_epoch"] == history["campaign_epoch"]).into();
            }
            if row["status"] == "in_progress" {
                if let Some(paths) = footprint(&row) {
                    live_paths.extend(paths);
                }
            }
            if row["kind"] == "track" || row["kind"] == "dream" {
                continue;
            }
            all.push(row);
        }
        for candidate in rows(&state["steward"], "missing_blockers") {
            if !done_ids.contains(text(candidate, "blocked_by")) {
                missing_blockers.insert((root.to_string(), text(candidate, "id").to_string()));
            }
        }
        let all_referenced_done = |raw: &str| -> bool {
            let ids = manna_ids_in_text(raw);
            !ids.is_empty() && ids.iter().all(|id| done_ids.contains(id))
        };
        let owns_in_progress = |agent: &str| -> bool {
            !agent.is_empty()
                && in_progress_owners
                    .iter()
                    .any(|c| identities_match(agent, c))
        };

        // Claims include exact proof-bound owners, and focus paths cover
        // working peers even when an older caller did not register claims.
        // Idle sessions with zero in-progress Manna items (or leftovers from
        // already-done Manna items) are not live workers editing files.
        for claim in rows(&state["coord"], "claims") {
            let status = text(claim, "owner_status");
            if matches!(status, "active" | "idle" | "unknown") {
                let owner = text(claim, "owner");
                let reason_done = all_referenced_done(text(claim, "reason"));
                let idle_non_worker = status == "idle" && !owns_in_progress(owner);
                if reason_done || idle_non_worker {
                    continue;
                }
                if let Some(p) = path(root, text(claim, "path")) {
                    live_paths.push(p);
                } else {
                    unknown_roots.push(root.to_string());
                }
            }
        }
        for peer in rows(state, "peers") {
            let status = text(peer, "status");
            if matches!(status, "active" | "idle") && peer["mode"] != "read-only" {
                let agent_id = text(peer, "agent_id");
                if !owns_in_progress(agent_id)
                    && (status == "idle" || all_referenced_done(text(peer, "goal")))
                {
                    continue;
                }
                for p in rows(peer, "paths") {
                    if let Some(p) = p.as_str().and_then(|p| path(root, p)) {
                        live_paths.push(p);
                    } else {
                        unknown_roots.push(root.to_string());
                    }
                }
            }
        }
    }
    let open_blockers: HashSet<(String, String)> = all
        .iter()
        .filter(|r| r["status"] != "done")
        .flat_map(|row| {
            let root = text(row, "board_root").to_string();
            let mut pairs: Vec<(String, String)> = rows(row, "blocked_by")
                .iter()
                .filter_map(Value::as_str)
                .map(|id| (root.clone(), id.to_string()))
                .collect();
            for relation in rows(row, "relations")
                .iter()
                .filter(|rel| rel["kind"] == "depends_on")
            {
                if let Some(found) = targets.get(text(relation, "to")) {
                    for target in found {
                        pairs.push((
                            text(target, "board_root").to_string(),
                            text(target, "id").to_string(),
                        ));
                    }
                }
            }
            pairs
        })
        .collect();
    let (scheduled, done_earlier) = campaign(all, &missing_blockers);
    let mut waves = vec![wave(1)];
    for (n, mut row) in scheduled {
        while waves.len() <= n {
            waves.push(wave(waves.len() + 1));
        }
        let st = &row["steward"];
        let is_operator_check = st["fresh"] == true
            && (st["work_kind"] == "check"
                || row["decision"] == true
                || row["dispatch_resolved"]["actor"] == "operator");
        if is_operator_check {
            let key = (
                text(&row, "board_root").to_string(),
                text(&row, "id").to_string(),
            );
            row["check_role"] = if open_blockers.contains(&key) {
                "gate".into()
            } else {
                "leaf".into()
            };
        }
        let st = &row["steward"];
        let section = if row["status"] == "done" {
            Some(("completed", ""))
        } else if row["wave_cycle"] == true {
            Some(("waiting", "dependency_cycle"))
        } else if row["status"] == "in_progress" {
            Some(("active", ""))
        } else if st["fresh"] != true {
            Some(("folded_verify_and_specs", "uncataloged_or_stale"))
        } else if is_operator_check {
            Some(("folded_checks", "operator_check"))
        } else if st["work_kind"] == "maintenance" {
            Some(("folded_maintenance", "maintenance"))
        } else if (st["work_kind"] != "build" && st["work_kind"] != "live_run")
            || st["readiness"] != "ready"
        {
            Some(("folded_verify_and_specs", "needs_spec_or_non_build"))
        } else {
            None
        };
        if let Some((section, reason)) = section {
            push(&mut waves[n], section, row, reason);
            continue;
        }
        let Some(paths) = footprint(&row) else {
            push(
                &mut waves[n],
                "folded_verify_and_specs",
                row,
                "missing_or_invalid_footprint",
            );
            continue;
        };
        let state = states
            .iter()
            .find(|s| s["root"] == row["board_root"])
            .unwrap();
        let local_done = rows(&row, "blocked_by").iter().all(|id| {
            rows(state, "all")
                .iter()
                .any(|r| r["id"] == *id && r["status"] == "done")
        });
        let remote_done = rows(&row, "relations")
            .iter()
            .filter(|r| r["kind"] == "depends_on")
            .all(|relation| {
                if let Some(found) = targets.get(text(relation, "to")) {
                    found.len() == 1 && found[0]["status"] == "done"
                } else if states.iter().any(|s| {
                    let id = text(&s["board"], "board_id");
                    !id.is_empty() && text(relation, "to").starts_with(&format!("manna://{id}/"))
                }) {
                    false // an explicit linked snapshot is authoritative, even for a missing row
                } else {
                    relation["resolution"]["state"] == "resolved"
                        && relation["resolution"]["issue"]["status"] == "done"
                }
            });
        let reason = if unknown_roots.iter().any(|r| r == text(&row, "board_root")) {
            "observation_unavailable"
        } else if !local_done || !remote_done {
            "dependencies_not_done"
        } else if missing_blockers.contains(&(
            text(&row, "board_root").to_string(),
            text(&row, "id").to_string(),
        )) {
            "suspected_missing_blocker"
        } else if paths
            .iter()
            .any(|p| live_paths.iter().any(|q| overlaps(p, q)))
        {
            "live_coord_overlap"
        } else {
            ""
        };
        if !reason.is_empty() {
            // Do not extend `live_paths` with an unclaimed item's untouched
            // paths: `campaign()` already spaces overlapping unclaimed items
            // across Waves 1..K, while `live_coord_overlap` must truthfully
            // reflect only paths held by genuinely live workers.
            push(&mut waves[n], "waiting", row, reason);
            continue;
        }
        if row["steward"]["work_kind"] == "live_run" {
            push(
                &mut waves[n],
                "folded_verify_and_specs",
                row,
                "live_surface_serial",
            );
            continue;
        }
        push(&mut waves[n], "launchable_builders", row, "");
    }
    for wave in &mut waves {
        let mut groups: BTreeMap<String, Vec<Value>> = BTreeMap::new();
        for row in rows(wave, "launchable_builders") {
            groups
                .entry(format!(
                    "{}:{}",
                    text(row, "board_root"),
                    text(&row["steward"], "circuit")
                ))
                .or_default()
                .push(row.clone());
        }
        let mut groups: Vec<Value> = groups
            .into_values()
            .map(|items| {
                json!({
            "board_root": items[0]["board_root"], "circuit": items[0]["steward"]["circuit"],
            "updated_at": items[0]["updated_at"], "items": items})
            })
            .collect();
        groups.sort_by(|a, b| priority_cmp(&a["items"][0], &b["items"][0]));
        wave["circuit_groups"] = json!(groups);
    }
    json!({"schema": "manna-dispatch-plan/1", "summary": {"current_wave": current_wave(&waves)},
        "waves": waves, "done_earlier": done_earlier,
        "boards": states.iter().map(|s| json!({"root":s["root"],"board_id":s["board"]["board_id"],"steward":s["steward"]})).collect::<Vec<_>>()})
}

pub(crate) const SECTIONS: [&str; 7] = [
    "active",
    "launchable_builders",
    "folded_maintenance",
    "folded_verify_and_specs",
    "folded_checks",
    "waiting",
    "completed",
];

/// Project the canonical plan after packing. Filters never promote a later
/// wave, discard a reservation during packing, or turn waiting work into builds.
pub fn report(state: &Value, circuit: Option<&str>, track: Option<&str>) -> Value {
    let mut plan = state["dispatch_plan"].clone();
    let matches = |row: &Value| {
        circuit.is_none_or(|id| text(&row["steward"], "circuit") == id)
            && track.is_none_or(|id| text(row, "track") == id)
    };
    for wave in plan["waves"].as_array_mut().into_iter().flatten() {
        for section in SECTIONS {
            if let Some(items) = wave[section].as_array_mut() {
                items.retain(&matches);
            }
        }
        if let Some(groups) = wave["circuit_groups"].as_array_mut() {
            for group in groups.iter_mut() {
                if let Some(items) = group["items"].as_array_mut() {
                    items.retain(&matches);
                }
            }
            groups.retain(|g| !rows(g, "items").is_empty());
        }
    }
    if let Some(items) = plan["done_earlier"].as_array_mut() {
        items.retain(&matches);
    }
    let mut summary = serde_json::Map::new();
    summary.insert(
        "current_wave".into(),
        plan["summary"]["current_wave"].clone(),
    );
    for section in SECTIONS {
        let count: usize = rows(&plan, "waves")
            .iter()
            .map(|w| rows(w, section).len())
            .sum();
        summary.insert(section.into(), count.into());
    }
    let live_runs = rows(&plan, "waves")
        .iter()
        .flat_map(|w| rows(w, "folded_verify_and_specs"))
        .filter(|row| text(row, "dispatch_reason") == "live_surface_serial")
        .count();
    summary.insert("live_runs".into(), live_runs.into());
    summary.insert("waves".into(), rows(&plan, "waves").len().into());
    plan["summary"] = summary.into();
    plan["steward"] = json!(rows(&plan, "boards")
        .iter()
        .map(|b| json!({
            "board_root": b["root"], "board_id": b["board_id"], "catalog": b["steward"]
        }))
        .collect::<Vec<_>>());
    plan
}

fn joined(values: &[Value]) -> String {
    values
        .iter()
        .filter_map(Value::as_str)
        .collect::<Vec<_>>()
        .join(", ")
}

fn render_row(out: &mut String, row: &Value, report: &Value) {
    use std::fmt::Write;
    let st = &row["steward"];
    let slot = row["order"]
        .as_u64()
        .map(|n| format!(" [slot {}]", n + 1))
        .unwrap_or_default();
    let priority = text(st, "priority").to_uppercase();
    let title = [
        text(st, "display_title"),
        text(row, "display_title"),
        text(row, "title"),
    ]
    .into_iter()
    .find(|s| !s.is_empty())
    .unwrap_or("(untitled)");
    let dispatch = &row["dispatch_resolved"];
    let _ = writeln!(
        out,
        "  {}{} [{}] {} | {} · {}",
        text(row, "id"),
        slot,
        if priority.is_empty() {
            "unrated"
        } else {
            &priority
        },
        title,
        text(dispatch, "runtime"),
        text(dispatch, "level")
    );
    if rows(report, "boards").len() > 1 {
        let _ = writeln!(out, "    board: {}", text(row, "board_root"));
    }
    let paths = rows(&st["footprint"], "paths")
        .iter()
        .chain(rows(&st["footprint"], "shared_surfaces"))
        .cloned()
        .collect::<Vec<_>>();
    let _ = writeln!(out, "    touch_paths: {}", joined(&paths));
    if row["status"] == "in_progress" {
        let _ = writeln!(out, "    claimant: {}", text(row, "claimed_by"));
    }
    if st["work_kind"] == "live_run" {
        let _ = writeln!(
            out,
            "    live_surfaces: {}",
            joined(rows(st, "live_surfaces"))
        );
    }
    let reason = text(row, "dispatch_reason");
    if !reason.is_empty() {
        let _ = writeln!(out, "    reason: {reason}");
    }
    if !rows(row, "blocked_by").is_empty() {
        let _ = writeln!(out, "    blocked_by: {}", joined(rows(row, "blocked_by")));
    }
    if reason == "suspected_missing_blocker" {
        for board in rows(report, "boards")
            .iter()
            .filter(|b| b["root"] == row["board_root"])
        {
            for blocker in rows(&board["steward"], "missing_blockers")
                .iter()
                .filter(|b| b["id"] == row["id"])
            {
                let _ = writeln!(
                    out,
                    "    suspected blocked_by: {} | {}",
                    text(blocker, "blocked_by"),
                    text(blocker, "rationale")
                );
            }
        }
    }
}

/// Render only canonical sections and circuit order, with no scheduling rules.
pub fn render_report(report: &Value, all: bool) -> String {
    use std::fmt::Write;
    let mut out = String::new();
    for board in rows(report, "boards") {
        let st = &board["steward"];
        let _ = writeln!(out, "Board: {}", text(board, "root"));
        if st["fresh"] == true {
            let _ = writeln!(out, "Steward: fresh");
        } else {
            let _ = writeln!(
                out,
                "Steward: stale_items={} invalid_items={} | run agent-do manna sync",
                st["stale_items"], st["invalid_items"]
            );
            if let Some(error) = st["error"].as_str() {
                let _ = writeln!(out, "  {error}");
            }
        }
    }
    for wave in rows(report, "waves") {
        let number = wave["number"].as_u64().unwrap_or(0);
        let n = rows(wave, "launchable_builders").len();
        let pace = if report["summary"]["current_wave"] == number {
            "launchable now"
        } else {
            "paced after earlier waves"
        };
        let _ = writeln!(out, "\nWave {number} ({n} builders {pace})");
        for group in rows(wave, "circuit_groups") {
            let _ = writeln!(out, "  Circuit: {}", text(group, "circuit"));
            for row in rows(group, "items") {
                render_row(&mut out, row, report);
            }
        }
        for (section, label) in [
            ("completed", "Completed"),
            ("active", "Active"),
            ("folded_verify_and_specs", "Live Runs (launch individually)"),
            ("waiting", "Waiting"),
        ] {
            let items: Vec<_> = rows(wave, section)
                .iter()
                .filter(|r| {
                    section != "folded_verify_and_specs"
                        || r["dispatch_reason"] == "live_surface_serial"
                })
                .collect();
            if !items.is_empty() {
                let _ = writeln!(out, "\n{label} ({})", items.len());
                for row in items {
                    render_row(&mut out, row, report);
                }
            }
        }
        let gating_checks: Vec<_> = rows(wave, "folded_checks")
            .iter()
            .filter(|r| r["check_role"] == "gate")
            .collect();
        if !gating_checks.is_empty() {
            let _ = writeln!(out, "\nHuman Gates ({})", gating_checks.len());
            for row in &gating_checks {
                render_row(&mut out, row, report);
            }
        }
        for section in [
            "folded_maintenance",
            "folded_verify_and_specs",
            "folded_checks",
        ] {
            let items: Vec<_> = rows(wave, section)
                .iter()
                .filter(|r| r["dispatch_reason"] != "live_surface_serial")
                .collect();
            let role_note = if section == "folded_checks" && !items.is_empty() {
                let gates = items.iter().filter(|r| r["check_role"] == "gate").count();
                let leaves = items.len().saturating_sub(gates);
                format!(" ({gates} gates, {leaves} leaf checks)")
            } else {
                String::new()
            };
            let _ = writeln!(
                out,
                "{section}: {}{}{}",
                items.len(),
                role_note,
                if all { "" } else { " (expand with --all)" }
            );
            if all {
                for row in items {
                    render_row(&mut out, row, report);
                }
            }
        }
    }
    out
}

/// Register exactly the fresh catalog footprint, through Coord's supported
/// commands. A partial failure retains the Manna claim and is an error, never
/// a successful claim receipt or a stolen/released assignment.
pub fn bind_claim(
    root: &Path,
    issue: &crate::issue::Issue,
    agent_do: &Path,
) -> Result<Value, String> {
    let snapshot = crate::steward::resolve_steward_snapshot(root, std::slice::from_ref(issue));
    let Some(item) = snapshot.items.get(&issue.id).filter(|item| item.fresh) else {
        return Ok(json!({"status":"skipped", "reason":"uncataloged_or_stale"}));
    };
    let paths = item.entry.footprint.all_paths();
    let root_string = root
        .canonicalize()
        .map_err(|e| e.to_string())?
        .to_string_lossy()
        .into_owned();
    if paths.iter().any(|p| path(&root_string, p).is_none()) {
        return Err("fresh footprint contains an invalid path".into());
    }
    if paths.is_empty() {
        return Ok(json!({"status":"skipped", "reason":"empty_footprint"}));
    }
    let call = |args: &[&str]| -> Result<Value, String> {
        let result =
            crate::state::coord_json_command(root, agent_do, args, Duration::from_secs(10))?;
        if result["success"] != true {
            return Err(format!(
                "coord refused footprint binding: {}",
                result["error"]
            ));
        }
        Ok(result)
    };
    // Recover claims left by older Lead-close callers as well. Observation is
    // only a candidate filter: the guarded release rechecks canonical Manna
    // state and exact Coord ownership while holding both locks.
    let claims = call(&["claims", "--json", "--observe"])?;
    let issues = crate::store::MannaStore::new(root)
        .load_issues_strict()
        .map_err(|error| error.to_string())?;
    let done: HashSet<&str> = issues
        .iter()
        .filter(|row| row.status == crate::issue::IssueStatus::Done)
        .map(|row| row.id.as_str())
        .collect();
    let targets: Vec<_> = paths.iter().filter_map(|p| path(&root_string, p)).collect();
    for claim in rows(&claims, "claims") {
        let ids = manna_ids_in_text(text(claim, "reason"));
        if ids.is_empty() || !ids.iter().all(|id| done.contains(id)) {
            continue;
        }
        let raw = text(claim, "path");
        if path(&root_string, raw).is_some_and(|p| targets.iter().any(|q| overlaps(&p, q))) {
            call(&["--json", "release", raw, "--done-item", ids[0]])?;
        }
    }
    let goal = format!("{}: {}", issue.id, issue.title);
    let mut args = vec!["focus", "set", &goal, "--phase", "building", "--json"];
    for p in &paths {
        args.extend(["--path", p]);
    }
    call(&args)?;
    for p in &paths {
        call(&["claim", p, "--reason", &issue.id, "--json"])?;
    }
    Ok(json!({"status":"bound","paths": paths}))
}

/// A Lead may close another worker's item by evidence. Coord rechecks the
/// terminal board row and exact worker binding under Manna -> Coord locks;
/// changing this process's identity is neither necessary nor permitted.
pub fn unbind_completed_claim(root: &Path, issue_id: &str, agent_do: &Path) -> Vec<String> {
    let claims = match crate::state::coord_json_command(
        root,
        agent_do,
        &["claims", "--json", "--observe"],
        Duration::from_secs(5),
    ) {
        Ok(claims) => claims,
        Err(error) => {
            return vec![format!(
                "Coord completed-claim cleanup unavailable: {error}"
            )]
        }
    };
    let mut warnings = Vec::new();
    for claim in rows(&claims, "claims") {
        if !manna_ids_in_text(text(claim, "reason")).contains(&issue_id) {
            continue;
        }
        let path = text(claim, "path");
        if path.is_empty() {
            continue;
        }
        let result = crate::state::coord_json_command(
            root,
            agent_do,
            &["--json", "release", path, "--done-item", issue_id],
            Duration::from_secs(5),
        );
        match result {
            Ok(value) if value["success"] == true => (),
            Ok(value) => warnings.push(format!("Coord retained {path}: {}", value["error"])),
            Err(error) => warnings.push(format!("Coord retained {path}: {error}")),
        }
    }
    warnings
}

/// Best-effort cleanup of the caller's Coord footprint when `issue_id` closes
/// or is abandoned. Inspects via `--observe` first so callers holding no
/// matching claim or focus (such as a Lead closing by evidence) never mutate
/// or renew their own Coord record.
pub fn unbind_claim(
    root: &Path,
    issue_id: &str,
    caller_session_id: &str,
    has_other_in_progress: bool,
    agent_do: &Path,
) {
    if issue_id.is_empty() || caller_session_id.is_empty() {
        return;
    }
    let peers = crate::state::coord_json_command(
        root,
        agent_do,
        &["peers", "--all", "--json", "--observe"],
        Duration::from_secs(5),
    )
    .ok();
    let is_caller = |id: &str| {
        let peer = peers.as_ref().and_then(|view| {
            rows(view, "peers")
                .iter()
                .find(|peer| text(peer, "agent_id") == id)
        });
        match peer.and_then(|peer| peer["manna"]["session"].as_str()) {
            Some(session) => session == caller_session_id,
            None => identities_match(id, caller_session_id),
        }
    };
    if let Ok(claims) = crate::state::coord_json_command(
        root,
        agent_do,
        &["claims", "--json", "--observe"],
        Duration::from_secs(5),
    ) {
        for claim in rows(&claims, "claims") {
            let owner = text(claim, "owner");
            if is_caller(owner) && manna_ids_in_text(text(claim, "reason")).contains(&issue_id) {
                let p = text(claim, "path");
                if !p.is_empty() {
                    let _ = crate::state::coord_json_command(
                        root,
                        agent_do,
                        &["--json", "release", p],
                        Duration::from_secs(5),
                    );
                }
            }
        }
    }
    if !has_other_in_progress {
        if let Some(peers) = &peers {
            let should_clear = rows(&peers, "peers").iter().any(|peer| {
                let id = text(peer, "agent_id");
                if !is_caller(id) {
                    return false;
                }
                let goal = peer
                    .get("focus")
                    .and_then(|f| f.get("goal"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                manna_ids_in_text(goal).contains(&issue_id)
            });
            if should_clear {
                let _ = crate::state::coord_json_command(
                    root,
                    agent_do,
                    &["--json", "focus", "clear"],
                    Duration::from_secs(5),
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn item(id: &str, paths: &[&str]) -> Value {
        json!({"id":id,"kind":"item","status":"open","updated_at":"2026-12-01T00:00:00Z",
            "blocked_by":[],"relations":[],"steward":{"fresh":true,"work_kind":"build",
            "readiness":"ready","circuit":"main","footprint":{"paths":paths,"shared_surfaces":[]}}})
    }
    fn board(items: Vec<Value>) -> Value {
        json!({"root":"/board/a","board":{"board_id":"mb-a"},"all":items,"coord":{"observed":true,"claims":[]},"peers":[]})
    }
    fn builders(plan: &Value) -> Vec<String> {
        rows(plan, "waves")
            .iter()
            .flat_map(|w| rows(w, "launchable_builders"))
            .map(|r| text(r, "id").to_string())
            .collect()
    }
    fn ordered(id: &str, order: u64, paths: &[&str]) -> Value {
        let mut row = item(id, paths);
        row["order"] = order.into();
        row
    }

    #[test]
    fn campaign_dependency_stages_survive_completion() {
        let a = ordered("a", 0, &["a"]);
        let mut b = ordered("b", 1, &["b"]);
        b["blocked_by"] = json!(["a"]);
        let mut c = ordered("c", 2, &["c"]);
        c["blocked_by"] = json!(["b"]);
        let mut snapshot = board(vec![a, b, c]);
        let before = derive(&[snapshot.clone()]);
        assert_eq!(before["summary"]["current_wave"], 1);
        assert_eq!(before["waves"][1]["waiting"][0]["id"], "b");
        assert_eq!(before["waves"][2]["waiting"][0]["id"], "c");
        snapshot["all"][0]["status"] = "done".into();
        let after = derive(&[snapshot.clone()]);
        assert_eq!(after["waves"][0]["completed"][0]["id"], "a");
        assert_eq!(after["waves"][1]["launchable_builders"][0]["id"], "b");
        assert_eq!(after["summary"]["current_wave"], 2);
        snapshot["all"][1]["status"] = "done".into();
        let after = derive(&[snapshot]);
        assert_eq!(after["summary"]["current_wave"], 3);
    }

    #[test]
    fn campaign_stamps_preserve_footprint_cohort_and_reset_next_epoch() {
        let mut a = ordered("a", 0, &["shared"]);
        a["status"] = "done".into();
        // Done rows can lose their catalog footprint; the frozen cohort is sufficient.
        a["steward"] = Value::Null;
        let b = ordered("b", 1, &["shared"]);
        let mut ancient = ordered("ancient", 2, &["shared"]);
        ancient["status"] = "done".into();
        let mut snapshot = board(vec![a, b, ancient]);
        snapshot["wave_history"] = json!({"campaign_epoch":1,"assignments":{
            "a":{"wave":1,"campaign_epoch":1},"b":{"wave":2,"campaign_epoch":1},
            "ancient":{"wave":40,"campaign_epoch":0}}});
        let plan = derive(&[snapshot.clone()]);
        assert_eq!(plan["summary"]["current_wave"], 2);
        assert_eq!(plan["waves"][0]["completed"][0]["id"], "a");
        assert_eq!(plan["waves"][1]["launchable_builders"][0]["id"], "b");
        assert_eq!(plan["done_earlier"][0]["id"], "ancient");
        snapshot["all"][1]["status"] = "done".into();
        assert!(derive(&[snapshot.clone()])["summary"]["current_wave"].is_null());
        snapshot["wave_history"]["campaign_epoch"] = 2.into();
        snapshot["all"]
            .as_array_mut()
            .unwrap()
            .push(ordered("new", 3, &["shared"]));
        let plan = derive(&[snapshot]);
        assert_eq!(plan["summary"]["current_wave"], 1);
        assert_eq!(plan["waves"][0]["launchable_builders"][0]["id"], "new");
        assert_eq!(rows(&plan, "done_earlier").len(), 3);
    }

    #[test]
    fn campaign_closed_track_history_excluded_but_cross_board_ancestors_retained() {
        let mut old = ordered("old", 0, &["old"]);
        old["status"] = "done".into();
        old["track"] = "old-track".into();
        let mut current = ordered("new", 1, &["new"]);
        current["track"] = "new-track".into();
        let mut a = board(vec![old, current]);
        a["wave_history"] = json!({"campaign_epoch":1,"assignments":{
            "old":{"wave":30,"campaign_epoch":1}}});
        assert_eq!(rows(&derive(&[a.clone()]), "waves").len(), 1);
        let mut b = board(vec![item("downstream", &["elsewhere"])]);
        b["root"] = "/board/b".into();
        b["board"]["board_id"] = "mb-b".into();
        b["all"][0]["relations"] = json!([{"kind":"depends_on","to":"manna://mb-a/old"}]);
        // Starting a new epoch on the upstream board cannot renumber an
        // older stage still referenced by an unfinished cross-board item.
        a["wave_history"]["campaign_epoch"] = 2.into();
        let plan = derive(&[a, b]);
        assert_eq!(plan["waves"][29]["completed"][0]["id"], "old");
        assert_eq!(
            plan["waves"][30]["launchable_builders"][0]["id"],
            "downstream"
        );
    }

    #[test]
    fn campaign_cycles_fail_closed_without_unbounded_wave_growth() {
        let mut a = item("a", &["a"]);
        let mut b = item("b", &["b"]);
        a["blocked_by"] = json!(["b"]);
        b["blocked_by"] = json!(["a"]);
        let plan = derive(&[board(vec![a, b])]);
        assert!(builders(&plan).is_empty());
        assert_eq!(rows(&plan["waves"][0], "waiting").len(), 2);
        assert_eq!(
            plan["waves"][0]["waiting"][0]["dispatch_reason"],
            "dependency_cycle"
        );
    }

    #[test]
    fn dispatch_priority_and_circuit_groups_follow_handoff_then_steward_then_recency() {
        let mut cases = vec![
            ordered("ranked-p3", 0, &["a"]),
            ordered("ranked-p0", 1, &["b"]),
            item("p0", &["c"]),
            item("p1-new", &["d"]),
            item("p1-old-a", &["e"]),
            item("p1-old-b", &["f"]),
            item("p2", &["g"]),
            item("p3", &["h"]),
            item("unknown", &["i"]),
        ];
        for (row, priority) in cases
            .iter_mut()
            .zip(["p3", "p0", "p0", "p1", "p1", "p1", "p2", "p3", "other"])
        {
            row["steward"]["priority"] = priority.into();
            row["steward"]["circuit"] = row["id"].clone();
        }
        cases[3]["updated_at"] = "2026-12-02T00:00:00Z".into();
        cases[8]["updated_at"] = "2026-12-03T00:00:00Z".into();
        cases[5]["steward"]["circuit"] = "p1-old-a".into();
        cases.reverse();
        let plan = derive(&[board(cases)]);
        assert_eq!(
            builders(&plan),
            [
                "ranked-p3",
                "ranked-p0",
                "p0",
                "p1-new",
                "p1-old-a",
                "p1-old-b",
                "p2",
                "p3",
                "unknown"
            ]
        );
        let groups = rows(&plan["waves"][0], "circuit_groups");
        assert_eq!(
            groups
                .iter()
                .map(|g| text(g, "circuit"))
                .collect::<Vec<_>>(),
            [
                "ranked-p3",
                "ranked-p0",
                "p0",
                "p1-new",
                "p1-old-a",
                "p2",
                "p3",
                "unknown"
            ]
        );
        assert_eq!(groups[4]["items"][0]["id"], "p1-old-a");
        assert_eq!(groups[4]["items"][1]["id"], "p1-old-b");

        // Equal order uses priority, then recency, board root, then ID.
        let mut a = ordered("z", 0, &["z"]);
        a["steward"]["priority"] = "p0".into();
        let mut b = ordered("a", 0, &["a"]);
        b["steward"]["priority"] = "p1".into();
        let mut second = board(vec![a.clone()]);
        second["root"] = "/board/b".into();
        assert_eq!(
            builders(&derive(&[second, board(vec![b, a])])),
            ["z", "z", "a"]
        );
        assert_eq!(
            derive(&[board(vec![
                ordered("max", u64::MAX, &["a"]),
                item("unranked", &["b"])
            ])])["waves"][0]["launchable_builders"][0]["id"],
            "max"
        );
    }

    #[test]
    fn dispatch_supply_bumped_footprints_reserve_every_earlier_wave() {
        let plan = derive(&[board(vec![
            ordered("slot35", 35, &["packages/directory"]),
            ordered("slot36", 36, &["apps/web/foo.ts"]),
            ordered("slot1", 1, &["supabase/migrations", "packages/directory"]),
            ordered("slot0", 0, &["supabase/migrations"]),
        ])]);
        let packs = rows(&plan, "waves")
            .iter()
            .map(|wave| {
                rows(wave, "launchable_builders")
                    .iter()
                    .map(|row| text(row, "id"))
                    .collect::<Vec<_>>()
            })
            .collect::<Vec<_>>();
        assert_eq!(
            packs,
            [vec!["slot0", "slot36"], vec!["slot1"], vec!["slot35"]]
        );
    }

    #[test]
    fn dispatch_live_overlap_blocks_only_genuinely_live_paths_and_preserves_wave_spacing() {
        let mut state = board(vec![
            ordered("first", 0, &["busy", "remaining"]),
            ordered("second", 1, &["remaining", "third"]),
            ordered("third", 2, &["third"]),
            ordered("disjoint", 3, &["elsewhere"]),
        ]);
        state["coord"]["claims"] = json!([{"path":"busy","owner_status":"active"}]);
        let plan = derive(&[state.clone()]);
        // Wave 1 only launches `disjoint` (`campaign()` already placed `second`
        // in Wave 2 and `third` in Wave 3), while `second` and `third` are NOT
        // falsely marked `live_coord_overlap` when zero live worker touches
        // `remaining` or `third`.
        assert_eq!(
            rows(&plan["waves"][0], "launchable_builders")
                .iter()
                .map(|r| text(r, "id"))
                .collect::<Vec<_>>(),
            ["disjoint"]
        );
        assert_eq!(builders(&plan), ["disjoint", "second", "third"]);
        let waiting: Vec<_> = rows(&plan, "waves")
            .iter()
            .flat_map(|w| rows(w, "waiting"))
            .collect();
        assert_eq!(waiting.len(), 1);
        assert_eq!(waiting[0]["id"], "first");
        assert_eq!(waiting[0]["dispatch_reason"], "live_coord_overlap");
        state["all"][0]["blocked_by"] = json!(["absent"]);
        assert_eq!(
            builders(&derive(&[state.clone()])),
            ["second", "disjoint", "third"]
        );
        state["all"][0]["blocked_by"] = json!([]);
        state["steward"] = json!({"missing_blockers":[{"id":"first","blocked_by":"absent"}]});
        assert_eq!(builders(&derive(&[state])), ["second", "disjoint", "third"]);
    }

    #[test]
    fn report_filters_after_packing_preserving_canonical_waves() {
        let first = ordered("first", 0, &["shared"]);
        let mut second = ordered("second", 1, &["shared/child"]);
        second["track"] = "track-b".into();
        second["steward"]["circuit"] = "selected".into();
        let mut state = board(vec![first, second]);
        state["steward"] = json!({"fresh":true,"stale_items":0});
        state["dispatch_plan"] = derive(&[state.clone()]);
        let full = report(&state, None, None);
        assert_eq!(full["waves"], state["dispatch_plan"]["waves"]);
        assert_eq!(full["boards"], state["dispatch_plan"]["boards"]);
        assert_eq!(full["summary"]["launchable_builders"], 2);
        let filtered = report(&state, Some("selected"), Some("track-b"));
        assert!(rows(&filtered["waves"][0], "launchable_builders").is_empty());
        assert_eq!(filtered["waves"][1]["number"], 2);
        assert_eq!(
            filtered["waves"][1]["circuit_groups"][0]["items"][0]["id"],
            "second"
        );
        assert_eq!(filtered["summary"]["launchable_builders"], 1);
        assert_eq!(filtered["steward"][0]["catalog"]["fresh"], true);
        let output = render_report(&filtered, false);
        assert!(output.contains("Wave 2 (1 builders paced after earlier waves)"));
        assert!(output.contains("second [slot 2]"));
        assert!(!output.contains("first [slot"));
        assert_eq!(
            report(&state, Some("absent"), None)["summary"]["launchable_builders"],
            0
        );
    }

    #[test]
    fn report_keeps_blocked_live_runs_waiting_and_linked_rationale() {
        let live = |id: &str| {
            let mut r = item(id, &[]);
            r["steward"]["work_kind"] = "live_run".into();
            r["steward"]["live_surfaces"] = json!(["staging_db"]);
            r
        };
        let mut primary = board(vec![live("serial")]);
        primary["steward"] = json!({"fresh":true});
        let mut linked = board(vec![live("held"), item("maintenance", &["docs"])]);
        linked["root"] = "/board/linked".into();
        linked["board"]["board_id"] = "mb-linked".into();
        linked["all"][1]["steward"]["work_kind"] = "maintenance".into();
        linked["steward"] = json!({"fresh":false,"stale_items":3,"invalid_items":0,
            "missing_blockers":[{"id":"held","blocked_by":"prerequisite","rationale":"Finish prerequisite first"}]});
        primary["dispatch_plan"] = derive(&[primary.clone(), linked]);
        let projected = report(&primary, None, None);
        assert_eq!(projected["summary"]["live_runs"], 1);
        assert_eq!(projected["summary"]["waiting"], 1);
        assert_eq!(projected["steward"][1]["catalog"]["stale_items"], 3);
        let compact = render_report(&projected, false);
        assert!(compact.contains("Live Runs (launch individually) (1)"));
        assert!(compact.contains("Waiting (1)"));
        assert!(compact.contains("stale_items=3"));
        assert!(compact.contains("suspected blocked_by: prerequisite | Finish prerequisite first"));
        assert!(compact.contains("live_surfaces: staging_db"));
        assert!(!compact.contains("  maintenance ["));
        assert!(render_report(&projected, true).contains("  maintenance ["));
    }

    #[test]
    fn dispatch_active_footprint_blocks_even_without_owner_coord_or_fresh_catalog() {
        for fresh in [true, false] {
            let mut active = item("active", &["packages/rag/src"]);
            active["status"] = "in_progress".into();
            active["steward"]["fresh"] = fresh.into();
            active["steward"]["footprint"]["shared_surfaces"] = json!(["index"]);
            let plan = derive(&[board(vec![
                active,
                item("overlap", &["packages/rag/src/a.rs"]),
                item("shared", &["index"]),
                item("free", &["packages/rag/other"]),
            ])]);
            assert_eq!(builders(&plan), ["free"]);
            assert_eq!(rows(&plan["waves"][0], "active").len(), 1);
            assert!(rows(&plan, "waves")
                .iter()
                .flat_map(|w| rows(w, "waiting"))
                .all(|r| r["dispatch_reason"] == "live_coord_overlap"));
            assert_eq!(
                rows(&plan, "waves")
                    .iter()
                    .map(|w| rows(w, "waiting").len())
                    .sum::<usize>(),
                2
            );
        }
    }

    #[test]
    fn dispatch_missing_blockers_are_board_scoped_and_require_every_target_done() {
        let mut a = board(vec![
            item("dependent", &["src/a"]),
            item("blocker", &["src/b"]),
        ]);
        a["steward"] = json!({"missing_blockers":[{"id":"dependent","blocked_by":"blocker"},{"id":"dependent","blocked_by":"absent"}]});
        let mut b = board(vec![item("dependent", &["src/a"])]);
        b["root"] = "/board/b".into();
        let plan = derive(&[a.clone(), b]);
        assert_eq!(builders(&plan), ["blocker", "dependent"]);
        assert_eq!(
            plan["waves"][0]["waiting"][0]["dispatch_reason"],
            "suspected_missing_blocker"
        );
        a["all"][1]["status"] = "done".into();
        assert!(builders(&derive(&[a.clone()])).is_empty());
        let mut absent = item("absent", &["other"]);
        absent["status"] = "done".into();
        a["all"].as_array_mut().unwrap().push(absent);
        assert_eq!(builders(&derive(&[a])), ["dependent"]);
    }

    #[test]
    fn framework_routes_are_literal_bounded_paths_and_conflict_by_component() {
        for route in [
            "apps/web/app/(cockpit)",
            "apps/web/app/orders/[id]/page.tsx",
            "apps/web/app/[[...slug]]/page.tsx",
            "apps/web/app/@modal/(.)peek",
        ] {
            assert_eq!(
                path("/board/a", route),
                Some(Path::new("/board/a").join(route))
            );
        }
        for invalid in [
            "",
            " ",
            "a/*",
            "a/?",
            "a/\0",
            "a/[id",
            "a/id]",
            "a/][",
            "a/[id/]/b",
            "../outside",
            "a/../../outside",
            "/board/b/outside",
        ] {
            assert!(path("/board/a", invalid).is_none(), "accepted {invalid:?}");
        }
        let plan = derive(&[board(vec![
            ordered("group", 0, &["apps/web/app/(cockpit)"]),
            ordered("dynamic", 1, &["apps/web/app/orders/[id]/page.tsx"]),
            ordered(
                "group-child",
                2,
                &["apps/web/app/(cockpit)/inventory/page.tsx"],
            ),
            ordered("dynamic-parent", 3, &["apps/web/app/orders/[id]"]),
        ])]);
        assert_eq!(
            builders(&plan),
            ["group", "dynamic", "group-child", "dynamic-parent"]
        );
        assert_eq!(rows(&plan["waves"][0], "launchable_builders").len(), 2);
        assert_eq!(rows(&plan, "waves").len(), 2);
    }

    #[cfg(unix)]
    #[test]
    fn paths_cannot_escape_through_symlinks() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("repo");
        std::fs::create_dir(&root).unwrap();
        std::os::unix::fs::symlink(tmp.path(), root.join("escape")).unwrap();
        assert!(path(root.to_str().unwrap(), "escape/outside").is_none());
    }

    #[cfg(unix)]
    #[test]
    fn binding_passes_literal_framework_routes_to_coord_and_refuses_invalid_paths() {
        use std::os::unix::fs::PermissionsExt;
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        std::fs::create_dir(root.join(".manna")).unwrap();
        std::fs::write(root.join(".manna/issues.jsonl"), "").unwrap();
        let issue = crate::issue::Issue::new("mn-aaaaaa".into(), "Route fixture".into()).unwrap();
        let routes = [
            "apps/web/app/(cockpit)",
            "apps/web/app/orders/[id]/page.tsx",
            "apps/web/app/[[...slug]]/page.tsx",
            "apps/web/app/@modal/(.)peek",
        ];
        let mut catalog = json!({"schema":"steward-catalog/2", "board":{}, "items":{
            &issue.id: {
                "content_hash":crate::steward::item_content_hash(&issue),
                "work_kind":"build", "display_title":"Route fixture", "summary":"Fixture",
                "priority":"p1", "circuit":"routes", "readiness":"ready",
                "footprint":{"paths":routes,"shared_surfaces":[]}
            }
        }});
        let catalog_path = root.join(".manna/steward.json");
        std::fs::write(&catalog_path, serde_json::to_vec(&catalog).unwrap()).unwrap();
        // A recording adapter tests the argument boundary. Real Coord lifecycle
        // behavior is tested separately; this fixture does not claim to run it.
        let adapter = root.join("agent-do");
        std::fs::write(&adapter, "#!/usr/bin/env python3\nimport json, sys\nwith open('calls.jsonl', 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\nprint(json.dumps({'success': True}))\n").unwrap();
        std::fs::set_permissions(&adapter, std::fs::Permissions::from_mode(0o755)).unwrap();
        assert_eq!(
            bind_claim(root, &issue, &adapter).unwrap()["paths"],
            json!(routes)
        );
        let calls = std::fs::read_to_string(root.join("calls.jsonl")).unwrap();
        let calls: Vec<Value> = calls
            .lines()
            .map(|s| serde_json::from_str(s).unwrap())
            .collect();
        assert_eq!(calls.len(), routes.len() + 2);
        assert_eq!(calls[0], json!(["coord", "claims", "--json", "--observe"]));
        for (call, route) in calls.iter().skip(2).zip(routes) {
            assert_eq!(
                *call,
                json!(["coord", "claim", route, "--reason", issue.id, "--json"])
            );
        }
        catalog["items"][&issue.id]["footprint"]["paths"] = json!(["apps/[broken"]);
        std::fs::write(&catalog_path, serde_json::to_vec(&catalog).unwrap()).unwrap();
        assert!(bind_claim(root, &issue, &adapter)
            .unwrap_err()
            .contains("invalid path"));
        assert_eq!(
            std::fs::read_to_string(root.join("calls.jsonl"))
                .unwrap()
                .lines()
                .count(),
            calls.len()
        );
    }
    #[test]
    fn live_runs_use_existing_sections_and_all_dependency_and_overlap_guards() {
        let live = |id: &str, paths: &[&str]| {
            let mut row = item(id, paths);
            row["steward"]["work_kind"] = "live_run".into();
            row["steward"]["live_surfaces"] = json!(["staging_db", "paid_llm_batch"]);
            row
        };
        let mut dependency = live("dependency", &[]);
        dependency["blocked_by"] = json!(["blocker"]);
        let mut remote = live("remote", &[]);
        remote["relations"] = json!([{"kind":"depends_on","to":"manna://mb-other/absent"}]);
        let mut snapshot = board(vec![
            live("ready", &[]),
            live("local_ready", &["free"]),
            live("overlap", &["busy/child"]),
            dependency,
            remote,
            live("suspect", &[]),
            item("blocker", &["other"]),
            live("invalid", &["../outside"]),
        ]);
        snapshot["coord"]["claims"] =
            json!([{"path":"busy","owner":"other-worker","owner_status":"active"}]);
        snapshot["steward"]["missing_blockers"] = json!([{"id":"suspect","blocked_by":"blocker"}]);
        let plan = derive(&[snapshot.clone()]);
        assert_eq!(plan["schema"], "manna-dispatch-plan/1");
        assert_eq!(builders(&plan), ["blocker"]);
        let first = &plan["waves"][0];
        for (id, reason) in [
            ("dependency", "dependencies_not_done"),
            ("remote", "dependencies_not_done"),
            ("suspect", "suspected_missing_blocker"),
            ("overlap", "live_coord_overlap"),
        ] {
            let row = rows(&plan, "waves")
                .iter()
                .flat_map(|w| rows(w, "waiting"))
                .find(|r| r["id"] == id)
                .unwrap();
            assert_eq!(row["dispatch_reason"], reason);
            assert_eq!(
                row["steward"]["live_surfaces"],
                json!(["staging_db", "paid_llm_batch"])
            );
        }
        for id in ["ready", "local_ready"] {
            let row = rows(first, "folded_verify_and_specs")
                .iter()
                .find(|r| r["id"] == id)
                .unwrap();
            assert_eq!(row["dispatch_reason"], "live_surface_serial");
        }
        assert_eq!(
            rows(first, "folded_verify_and_specs")
                .iter()
                .find(|r| r["id"] == "invalid")
                .unwrap()["dispatch_reason"],
            "missing_or_invalid_footprint"
        );
        let sections = [
            "active",
            "launchable_builders",
            "folded_maintenance",
            "folded_verify_and_specs",
            "folded_checks",
            "waiting",
        ];
        let placed: Vec<&str> = rows(&plan, "waves")
            .iter()
            .flat_map(|wave| {
                sections
                    .iter()
                    .flat_map(move |section| rows(wave, section).iter().map(|r| text(r, "id")))
            })
            .collect();
        assert_eq!(placed.len(), 8);
        assert_eq!(placed.iter().collect::<HashSet<_>>().len(), 8);
        // Resolving declared and suspected blockers moves both into the serial band.
        snapshot["all"][6]["status"] = "done".into();
        let resolved = derive(&[snapshot]);
        for id in ["dependency", "suspect"] {
            assert!(rows(&resolved, "waves")
                .iter()
                .flat_map(|w| rows(w, "folded_verify_and_specs"))
                .any(|r| r["id"] == id && r["dispatch_reason"] == "live_surface_serial"));
        }
    }

    #[test]
    fn dispatch_requires_fresh_build_ready_and_nonempty_valid_paths() {
        let mut cases = vec![
            item("ready", &["src/a"]),
            item("stale", &["src/b"]),
            item("missing", &["src/c"]),
            item("empty", &[]),
            item("spec", &["src/d"]),
            item("glob", &["src/*"]),
        ];
        cases[1]["steward"]["fresh"] = false.into();
        cases[2].as_object_mut().unwrap().remove("steward");
        cases[4]["steward"]["readiness"] = "needs_spec".into();
        for kind in ["verify", "maintenance", "check", "serial_driver"] {
            let mut row = item(kind, &[kind]);
            row["steward"]["work_kind"] = kind.into();
            cases.push(row);
        }
        let plan = derive(&[board(cases)]);
        assert_eq!(builders(&plan), ["ready"]);
        assert_eq!(rows(&plan["waves"][0], "folded_verify_and_specs").len(), 7);
        assert_eq!(rows(&plan["waves"][0], "folded_maintenance").len(), 1);
        assert_eq!(rows(&plan["waves"][0], "folded_checks").len(), 1);
    }
    #[test]
    fn dispatch_packs_prefixes_shared_surfaces_and_normalized_paths() {
        let mut a = item("a", &["src/a"]);
        let mut b = item("b", &["src/b"]);
        a["steward"]["footprint"]["shared_surfaces"] = json!(["project/index"]);
        b["steward"]["footprint"]["shared_surfaces"] = json!(["project/./index"]);
        let plan = derive(&[board(vec![
            a,
            b,
            item("c", &["src/x/../a/child"]),
            item("d", &["src/ab"]),
        ])]);
        assert_eq!(rows(&plan, "waves").len(), 2);
        assert_eq!(
            rows(&plan["waves"][0], "launchable_builders")
                .iter()
                .map(|r| text(r, "id"))
                .collect::<Vec<_>>(),
            ["a", "d"]
        );
        assert_eq!(builders(&plan).len(), 4);
    }
    #[test]
    fn dispatch_exact_tests_ignore_only_redundant_test_roots() {
        let plan = derive(&[board(vec![
            item("a", &["tests", "tests/a.rs"]),
            item("b", &["tests", "tests/b.rs"]),
            item("c", &["tests"]),
        ])]);
        assert_eq!(rows(&plan["waves"][0], "launchable_builders").len(), 2);
        assert_eq!(rows(&plan, "waves").len(), 2);
    }
    #[test]
    fn dispatch_live_claims_block_every_wave_and_unavailable_reads_close() {
        let mut state = board(vec![item("a", &["src/a"]), item("b", &["src/b"])]);
        state["coord"]["claims"] = json!([{"path":"src/a","owner_status":"active"}]);
        assert_eq!(builders(&derive(&[state.clone()])), ["b"]);
        state["coord"]["claims"][0]["owner_status"] = "dead".into();
        assert_eq!(builders(&derive(&[state.clone()])).len(), 2);
        state["coord"]["observed"] = false.into();
        assert!(builders(&derive(&[state])).is_empty());
    }
    #[test]
    fn dispatch_federation_requires_done_local_and_remote_targets() {
        let mut a = item("a", &["src/a"]);
        a["blocked_by"] = json!(["local"]);
        a["relations"] = json!([{"kind":"depends_on","to":"manna://mb-b/remote"}]);
        let mut local = item("local", &["local"]);
        local["status"] = "done".into();
        let mut remote = item("remote", &["src/a"]);
        remote["status"] = "in_progress".into();
        let mut second = board(vec![remote]);
        second["root"] = "/board/b".into();
        second["board"]["board_id"] = "mb-b".into();
        let first = board(vec![a, local]);
        assert!(builders(&derive(&[first.clone(), second.clone()])).is_empty());
        second["all"][0]["status"] = "done".into();
        assert_eq!(builders(&derive(&[first.clone(), second])), ["a"]);
        assert!(builders(&derive(&[first.clone()])).is_empty());
        let mut missing = first;
        missing["all"][0]["blocked_by"] = json!(["absent"]);
        assert!(builders(&derive(&[missing])).is_empty());
    }
    #[test]
    fn dispatch_linked_missing_target_cannot_fall_back_to_registry_done() {
        let mut a = item("a", &["src/a"]);
        a["relations"] = json!([{"kind":"depends_on", "to":"manna://mb-b/missing",
            "resolution":{"state":"resolved","issue":{"status":"done"}}}]);
        let mut linked = board(vec![]);
        linked["root"] = "/board/b".into();
        linked["board"]["board_id"] = "mb-b".into();
        assert!(builders(&derive(&[board(vec![a]), linked])).is_empty());
    }

    #[test]
    fn dispatch_board_paths_are_independent_and_circuits_freshest_first() {
        let a = board(vec![item("a", &["src/a"])]);
        let mut b = board(vec![item("b", &["src/a"])]);
        b["root"] = "/board/b".into();
        b["board"]["board_id"] = "mb-b".into();
        b["all"][0]["updated_at"] = "2026-12-02T00:00:00Z".into();
        let plan = derive(&[a, b]);
        assert_eq!(builders(&plan), ["b", "a"]);
        assert_eq!(
            plan["waves"][0]["circuit_groups"][0]["board_root"],
            "/board/b"
        );
    }

    #[test]
    fn dispatch_ignores_claims_and_idle_focus_from_done_manna_items_only() {
        let mut done_item = item("mn-12737a", &["src/a"]);
        done_item["status"] = "done".into();
        done_item["claimed_by"] = "claude-7371aa516d4a4c7d".into();

        let ready_a = item("mn-77b683", &["src/a"]);
        let ready_b = item("mn-0415e6", &["src/b"]);

        let mut state = board(vec![done_item, ready_a, ready_b]);
        // 1. Stale claim naming the done ticket and idle peer whose goal names the done ticket: neither blocks.
        state["coord"]["claims"] = json!([
            {"path": "src/a", "owner": "session-7371aa516d4a", "owner_status": "idle", "reason": "mn-12737a"},
            {"path": "src/b", "owner": "session-7371aa516d4a", "owner_status": "idle", "reason": "untagged helper"}
        ]);
        state["peers"] = json!([
            {
                "agent_id": "session-7371aa516d4a",
                "status": "idle",
                "mode": "writer",
                "goal": "Build mn-12737a: git-tracked steward catalog",
                "paths": ["src/a", "src/b"]
            }
        ]);
        assert_eq!(
            builders(&derive(&[state.clone()])),
            ["mn-0415e6", "mn-77b683"]
        );

        // 2. If that same session also holds an in_progress item, its untagged claims and focus DO block!
        let mut active_item = item("mn-aaaaaa", &["src/c"]);
        active_item["status"] = "in_progress".into();
        active_item["claimed_by"] = "claude-7371aa516d4a4c7d".into();
        let mut busy_state = state.clone();
        busy_state["all"].as_array_mut().unwrap().push(active_item);
        // src/a had explicit `--reason mn-12737a` (done), while focus still covers src/a & src/b for an in-progress owner!
        assert!(builders(&derive(&[busy_state])).is_empty());

        // 3. An unticketed active ad-hoc writer still blocks its claimed path.
        let mut adhoc = state;
        adhoc["coord"]["claims"] = json!([
            {"path": "src/a", "owner": "session-999999999999", "owner_status": "active", "reason": "manual edit"}
        ]);
        adhoc["peers"] = json!([]);
        assert_eq!(builders(&derive(&[adhoc])), ["mn-0415e6"]);
    }

    #[test]
    fn check_role_distinguishes_gating_human_checks_from_leaf_field_checks() {
        let mut gate_check = item("mn-c00001", &[]);
        gate_check["steward"]["work_kind"] = "check".into();
        let mut leaf_check = item("mn-c00002", &[]);
        leaf_check["steward"]["work_kind"] = "check".into();
        let mut downstream = item("mn-b00001", &["src/feature.rs"]);
        downstream["blocked_by"] = json!(["mn-c00001"]);

        let plan = derive(&[board(vec![gate_check, leaf_check, downstream])]);
        let wave1_checks = rows(&plan["waves"][0], "folded_checks");
        let gate = wave1_checks.iter().find(|r| r["id"] == "mn-c00001").unwrap();
        let leaf = wave1_checks.iter().find(|r| r["id"] == "mn-c00002").unwrap();
        assert_eq!(gate["check_role"], "gate");
        assert_eq!(leaf["check_role"], "leaf");

        let rendered = render_report(&report(&json!({"dispatch_plan": plan}), None, None), false);
        assert!(rendered.contains("Human Gates (1)"));
        assert!(rendered.contains("mn-c00001"));
        assert!(rendered.contains("folded_checks: 2 (1 gates, 1 leaf checks)"));
    }
}
