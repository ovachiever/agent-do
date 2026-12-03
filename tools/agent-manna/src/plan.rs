//! Read-only dispatch packing. The state rows carry the hash-checked
//! StewardSnapshot, never title guesses or a second classification engine.
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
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
    if raw.trim().is_empty() || raw.contains(['*', '?', '[', '\0']) {
        return None;
    }
    let joined = Path::new(root).join(raw);
    let mut out = PathBuf::new();
    for component in joined.components() {
        match component {
            Component::ParentDir => {
                out.pop();
            }
            Component::CurDir => (),
            other => out.push(other),
        }
    }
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
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let git = Path::new(root).join(".git");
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
fn overlaps(a: &Path, b: &Path) -> bool {
    a.starts_with(b) || b.starts_with(a)
}

fn footprint(row: &Value) -> Option<Vec<PathBuf>> {
    let fp = &row["steward"]["footprint"];
    let own = rows(fp, "paths");
    if own.is_empty() {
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
        "folded_checks": [], "waiting": []})
}
fn push(wave: &mut Value, section: &str, mut row: Value, reason: &str) {
    if !reason.is_empty() {
        row["dispatch_reason"] = reason.into();
    }
    wave[section].as_array_mut().unwrap().push(row);
}

/// Later waves are alternate non-overlapping packs of *currently* ready
/// builders. They never pretend a dependency has completed. Re-read before
/// dispatching any wave; live claims are checked against every pack.
pub fn derive(states: &[Value]) -> Value {
    let mut all = Vec::new();
    let mut targets: HashMap<String, Vec<&Value>> = HashMap::new();
    let mut live_paths = Vec::new();
    let mut unknown_roots = Vec::new();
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
        for row in rows(state, "all") {
            if !board_id.is_empty() {
                targets
                    .entry(format!("manna://{board_id}/{}", text(row, "id")))
                    .or_default()
                    .push(row);
            }
            if row["status"] == "done" || row["kind"] == "track" || row["kind"] == "dream" {
                continue;
            }
            let mut row = row.clone();
            row["board_root"] = root.into();
            row["board_id"] = state["board"]["board_id"].clone();
            all.push(row);
        }
        // Claims include exact proof-bound owners, and focus paths cover
        // working peers even when an older caller did not register claims.
        for claim in rows(&state["coord"], "claims") {
            if matches!(text(claim, "owner_status"), "active" | "idle" | "unknown") {
                if let Some(p) = path(root, text(claim, "path")) {
                    live_paths.push(p);
                } else {
                    unknown_roots.push(root.to_string());
                }
            }
        }
        for peer in rows(state, "peers") {
            if matches!(text(peer, "status"), "active" | "idle") && peer["mode"] != "read-only" {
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
    all.sort_by(|a, b| {
        text(b, "updated_at")
            .cmp(text(a, "updated_at"))
            .then_with(|| text(a, "board_root").cmp(text(b, "board_root")))
            .then_with(|| text(a, "id").cmp(text(b, "id")))
    });
    let mut waves = vec![wave(1)];
    let mut occupied: Vec<Vec<PathBuf>> = vec![Vec::new()];
    for row in all {
        let st = &row["steward"];
        let section = if row["status"] == "in_progress" {
            Some(("active", ""))
        } else if st["fresh"] != true {
            Some(("folded_verify_and_specs", "uncataloged_or_stale"))
        } else if st["work_kind"] == "check"
            || row["decision"] == true
            || row["dispatch_resolved"]["actor"] == "operator"
        {
            Some(("folded_checks", "operator_check"))
        } else if st["work_kind"] == "maintenance" {
            Some(("folded_maintenance", "maintenance"))
        } else if st["work_kind"] != "build" || st["readiness"] != "ready" {
            Some(("folded_verify_and_specs", "needs_spec_or_non_build"))
        } else {
            None
        };
        if let Some((section, reason)) = section {
            push(&mut waves[0], section, row, reason);
            continue;
        }
        let Some(paths) = footprint(&row) else {
            push(
                &mut waves[0],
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
        } else if paths
            .iter()
            .any(|p| live_paths.iter().any(|q| overlaps(p, q)))
        {
            "live_coord_overlap"
        } else {
            ""
        };
        if !reason.is_empty() {
            push(&mut waves[0], "waiting", row, reason);
            continue;
        }
        let n = occupied
            .iter()
            .position(|taken| !paths.iter().any(|p| taken.iter().any(|q| overlaps(p, q))))
            .unwrap_or(occupied.len());
        if n == waves.len() {
            waves.push(wave(n + 1));
            occupied.push(Vec::new());
        }
        occupied[n].extend(paths);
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
        groups.sort_by(|a, b| {
            text(b, "updated_at")
                .cmp(text(a, "updated_at"))
                .then_with(|| text(a, "board_root").cmp(text(b, "board_root")))
                .then_with(|| text(a, "circuit").cmp(text(b, "circuit")))
        });
        wave["circuit_groups"] = json!(groups);
    }
    json!({"schema": "manna-dispatch-plan/1", "waves": waves,
        "boards": states.iter().map(|s| json!({"root":s["root"],"board_id":s["board"]["board_id"]})).collect::<Vec<_>>()})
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
}
