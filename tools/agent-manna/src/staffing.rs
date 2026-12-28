//! Per-ticket dispatch staffing metadata and declarative `~/.agent-do/manna/staffing.yaml`
//! intent and tier-to-model resolution.
//!
//! Tickets store authored choices (`actor`, `intent`, `runtime`, `tier` or explicit `model` override,
//! `level`, `isolation`, `wave_hint`, `rationale`), never machine-resolved tier
//! models. `~/.agent-do/manna/staffing.yaml` maps `(runtime, tier)` to current
//! model identifiers at read time so board and supervisor clients pre-select
//! per-ticket models and launch waves without hardcoded model rot. Un-annotated
//! actionable work may receive deterministic, read-only intent recommendations.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::str::FromStr;

use clap::Args;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::issue::{Issue, IssueStatus, IssueType};

const STAFFING_VERSION: u32 = 1;
const MAX_MODEL_LEN: usize = 200;
const MAX_RATIONALE_LEN: usize = 2000;

fn default_staffing_version() -> u32 {
    STAFFING_VERSION
}

/// Who performs a dispatched ticket. Wave launch pre-flight starts
/// unlocked `builder` rows and skips `reviewer` and `operator` rows.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchActor {
    #[default]
    Builder,
    Reviewer,
    Operator,
}

impl std::fmt::Display for DispatchActor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DispatchActor::Builder => write!(f, "builder"),
            DispatchActor::Reviewer => write!(f, "reviewer"),
            DispatchActor::Operator => write!(f, "operator"),
        }
    }
}

impl FromStr for DispatchActor {
    type Err = String;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value.trim().to_ascii_lowercase().as_str() {
            "builder" => Ok(DispatchActor::Builder),
            "reviewer" => Ok(DispatchActor::Reviewer),
            "operator" => Ok(DispatchActor::Operator),
            _ => Err(format!(
                "Invalid dispatch actor '{}'. Valid options: builder, reviewer, operator",
                value
            )),
        }
    }
}

/// Coding CLI harness targeted for the ticket.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchRuntime {
    #[default]
    Codex,
    Claude,
    Antigravity,
    Opencode,
    Droid,
    Cursor,
    Amp,
}

impl std::fmt::Display for DispatchRuntime {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DispatchRuntime::Codex => write!(f, "codex"),
            DispatchRuntime::Claude => write!(f, "claude"),
            DispatchRuntime::Antigravity => write!(f, "antigravity"),
            DispatchRuntime::Opencode => write!(f, "opencode"),
            DispatchRuntime::Droid => write!(f, "droid"),
            DispatchRuntime::Cursor => write!(f, "cursor"),
            DispatchRuntime::Amp => write!(f, "amp"),
        }
    }
}

impl FromStr for DispatchRuntime {
    type Err = String;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value.trim().to_ascii_lowercase().as_str() {
            "codex" => Ok(DispatchRuntime::Codex),
            "claude" => Ok(DispatchRuntime::Claude),
            "antigravity" | "agy" => Ok(DispatchRuntime::Antigravity),
            "opencode" => Ok(DispatchRuntime::Opencode),
            "droid" | "factory" => Ok(DispatchRuntime::Droid),
            "cursor" | "cursor-agent" => Ok(DispatchRuntime::Cursor),
            "amp" | "ampcode" => Ok(DispatchRuntime::Amp),
            _ => Err(format!(
                "Invalid dispatch runtime '{}'. Valid options: codex, claude, antigravity, opencode, droid, cursor, amp",
                value
            )),
        }
    }
}

/// Declarative capability tier resolved through `~/.agent-do/manna/staffing.yaml`.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchTier {
    #[default]
    Flagship,
    Fast,
}

impl std::fmt::Display for DispatchTier {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DispatchTier::Flagship => write!(f, "flagship"),
            DispatchTier::Fast => write!(f, "fast"),
        }
    }
}

impl FromStr for DispatchTier {
    type Err = String;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value.trim().to_ascii_lowercase().as_str() {
            "flagship" => Ok(DispatchTier::Flagship),
            "fast" => Ok(DispatchTier::Fast),
            _ => Err(format!(
                "Invalid dispatch tier '{}'. Valid options: flagship, fast (pass --model <MODEL> for an explicit model override)",
                value
            )),
        }
    }
}

/// Reasoning / effort level passed to the worker harness.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchLevel {
    Low,
    #[serde(alias = "medium")]
    Med,
    High,
    Xhigh,
    #[default]
    Max,
}

impl std::fmt::Display for DispatchLevel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DispatchLevel::Low => write!(f, "low"),
            DispatchLevel::Med => write!(f, "med"),
            DispatchLevel::High => write!(f, "high"),
            DispatchLevel::Xhigh => write!(f, "xhigh"),
            DispatchLevel::Max => write!(f, "max"),
        }
    }
}

impl FromStr for DispatchLevel {
    type Err = String;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value.trim().to_ascii_lowercase().as_str() {
            "low" => Ok(DispatchLevel::Low),
            "med" | "medium" => Ok(DispatchLevel::Med),
            "high" => Ok(DispatchLevel::High),
            "xhigh" => Ok(DispatchLevel::Xhigh),
            "max" => Ok(DispatchLevel::Max),
            _ => Err(format!(
                "Invalid dispatch level '{}'. Valid options: low, med, high, xhigh, max",
                value
            )),
        }
    }
}

/// Checkout isolation policy for the dispatched worker.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DispatchIsolation {
    #[default]
    Worktree,
    Checkout,
}

impl std::fmt::Display for DispatchIsolation {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DispatchIsolation::Worktree => write!(f, "worktree"),
            DispatchIsolation::Checkout => write!(f, "checkout"),
        }
    }
}

impl FromStr for DispatchIsolation {
    type Err = String;

    fn from_str(value: &str) -> Result<Self, Self::Err> {
        match value.trim().to_ascii_lowercase().as_str() {
            "worktree" => Ok(DispatchIsolation::Worktree),
            "checkout" => Ok(DispatchIsolation::Checkout),
            _ => Err(format!(
                "Invalid dispatch isolation '{}'. Valid options: worktree, checkout",
                value
            )),
        }
    }
}

/// Durable per-ticket dispatch staffing metadata stored on an `Issue`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DispatchSpec {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub intent: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub actor: Option<DispatchActor>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub runtime: Option<DispatchRuntime>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tier: Option<DispatchTier>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub level: Option<DispatchLevel>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub isolation: Option<DispatchIsolation>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub wave_hint: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rationale: Option<String>,
}

impl DispatchSpec {
    pub fn is_empty(&self) -> bool {
        self.intent.is_none()
            && self.actor.is_none()
            && self.runtime.is_none()
            && self.tier.is_none()
            && self.model.is_none()
            && self.level.is_none()
            && self.isolation.is_none()
            && self.wave_hint.is_none()
            && self.rationale.is_none()
    }

    /// Normalize string whitespace and collapse an all-empty block to `None` so
    /// clearing the last remaining field never leaves `"dispatch":{}` on disk.
    pub fn into_normalized(mut self) -> Option<Self> {
        self.intent = self.intent.map(|value| value.trim().to_ascii_lowercase());
        self.model = self
            .model
            .map(|value| value.trim().to_string())
            .filter(|value| !value.is_empty());
        self.rationale = self
            .rationale
            .map(|value| value.trim().to_string())
            .filter(|value| !value.is_empty());
        (!self.is_empty()).then_some(self)
    }

    pub fn validate(&self) -> Result<(), String> {
        if let Some(intent) = self.intent.as_deref() {
            validate_intent_identifier(intent)?;
        }
        if self.is_empty() {
            return Err(
                "dispatch block cannot be empty; omit dispatch or specify at least one field"
                    .to_string(),
            );
        }
        if let Some(model) = self.model.as_deref() {
            validate_model_identifier(model, "dispatch.model")?;
        }
        if let Some(wave) = self.wave_hint {
            if wave == 0 {
                return Err("dispatch.wave_hint must be >= 1".to_string());
            }
        }
        if let Some(rationale) = self.rationale.as_deref() {
            if rationale.trim().is_empty() {
                return Err("dispatch.rationale must not be empty".to_string());
            }
            if rationale.len() > MAX_RATIONALE_LEN {
                return Err(format!(
                    "dispatch.rationale must be 1-{MAX_RATIONALE_LEN} bytes, got {}",
                    rationale.len()
                ));
            }
        }
        Ok(())
    }
}

fn validate_intent_identifier(value: &str) -> Result<(), String> {
    if value.is_empty()
        || value.len() > 64
        || !value
            .bytes()
            .all(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit() || b"_-".contains(&ch))
    {
        return Err("dispatch intent must be 1-64 ASCII characters [a-z0-9_-]".to_string());
    }
    Ok(())
}

fn validate_model_identifier(value: &str, field: &str) -> Result<(), String> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return Err(format!("{field} must not be empty"));
    }
    if trimmed.len() > MAX_MODEL_LEN {
        return Err(format!(
            "{field} must be 1-{MAX_MODEL_LEN} characters, got {}",
            trimmed.len()
        ));
    }
    if trimmed.chars().any(|ch| ch.is_control()) {
        return Err(format!("{field} must not contain control characters"));
    }
    Ok(())
}

fn parse_structured_dispatch(raw: &str) -> Result<DispatchSpec, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err(
            "Invalid --dispatch payload: expected a non-empty JSON or YAML mapping".to_string(),
        );
    }
    // Accept JSON first, then YAML mapping syntax; require an object/mapping so
    // scalars like `--dispatch flagship` fail loudly instead of misparsing.
    let value: serde_yaml::Value = serde_yaml::from_str(trimmed)
        .map_err(|error| format!("Invalid --dispatch payload: {error}"))?;
    if !value.is_mapping() {
        return Err(
            "Invalid --dispatch payload: expected a JSON or YAML object mapping dispatch fields"
                .to_string(),
        );
    }
    let spec: DispatchSpec = serde_yaml::from_value(value)
        .map_err(|error| format!("Invalid --dispatch payload: {error}"))?;
    let normalized = spec.into_normalized().ok_or_else(|| {
        "Invalid --dispatch payload: specify at least one dispatch field".to_string()
    })?;
    normalized.validate()?;
    Ok(normalized)
}

fn parse_wave_hint_positive(raw: &str) -> Result<u32, String> {
    let trimmed = raw.trim();
    let wave = trimmed.parse::<u32>().map_err(|_| {
        format!(
            "Invalid dispatch wave_hint '{}'. Expected an integer >= 1",
            raw
        )
    })?;
    if wave == 0 {
        return Err("Invalid dispatch wave_hint '0'. Expected an integer >= 1".to_string());
    }
    Ok(wave)
}

/// CLI flags for setting `dispatch` at `manna create` time.
#[derive(Args, Debug, Clone, Default)]
pub struct CreateDispatchArgs {
    /// Staffing intent resolved via ~/.agent-do/manna/staffing.yaml
    #[arg(long, alias = "dispatch-intent", value_name = "INTENT")]
    pub intent: Option<String>,
    /// Structured dispatch staffing block as JSON or YAML object
    #[arg(long, value_name = "JSON")]
    pub dispatch: Option<String>,

    /// Dispatch actor role (builder, reviewer, operator)
    #[arg(long, alias = "dispatch-actor", value_name = "ACTOR")]
    pub actor: Option<String>,

    /// Target worker runtime (codex, claude, antigravity, opencode, droid, cursor, amp)
    #[arg(long, alias = "dispatch-runtime", value_name = "RUNTIME")]
    pub runtime: Option<String>,

    /// Model capability tier resolved via ~/.agent-do/manna/staffing.yaml (flagship, fast)
    #[arg(long, alias = "dispatch-tier", value_name = "TIER")]
    pub tier: Option<String>,

    /// Explicit model override (takes precedence over --tier)
    #[arg(long, alias = "dispatch-model", value_name = "MODEL")]
    pub model: Option<String>,

    /// Reasoning/effort level (low, med, high, xhigh, max)
    #[arg(long, alias = "dispatch-level", value_name = "LEVEL")]
    pub level: Option<String>,

    /// Checkout isolation mode (worktree, checkout)
    #[arg(long, alias = "dispatch-isolation", value_name = "ISOLATION")]
    pub isolation: Option<String>,

    /// Minimum topological launch wave (>= 1)
    #[arg(long = "wave-hint", alias = "dispatch-wave-hint", value_name = "WAVE")]
    pub wave_hint: Option<String>,

    /// Concise staffing or wave placement rationale
    #[arg(long, alias = "dispatch-rationale", value_name = "TEXT")]
    pub rationale: Option<String>,
}

impl CreateDispatchArgs {
    pub fn has_any(&self) -> bool {
        self.intent.is_some()
            || self.dispatch.is_some()
            || self.actor.is_some()
            || self.runtime.is_some()
            || self.tier.is_some()
            || self.model.is_some()
            || self.level.is_some()
            || self.isolation.is_some()
            || self.wave_hint.is_some()
            || self.rationale.is_some()
    }

    pub fn build(&self) -> Result<Option<DispatchSpec>, String> {
        if !self.has_any() {
            return Ok(None);
        }
        let mut spec = match self.dispatch.as_deref() {
            Some(raw) => parse_structured_dispatch(raw)?,
            None => DispatchSpec::default(),
        };
        if let Some(intent) = &self.intent {
            spec.intent = Some(intent.clone());
        }
        if let Some(actor) = self.actor.as_deref() {
            spec.actor = Some(actor.parse::<DispatchActor>()?);
        }
        if let Some(runtime) = self.runtime.as_deref() {
            spec.runtime = Some(runtime.parse::<DispatchRuntime>()?);
        }
        if let Some(tier) = self.tier.as_deref() {
            spec.tier = Some(tier.parse::<DispatchTier>()?);
        }
        if let Some(model) = self.model.as_deref() {
            validate_model_identifier(model, "dispatch.model")?;
            spec.model = Some(model.trim().to_string());
        }
        if let Some(level) = self.level.as_deref() {
            spec.level = Some(level.parse::<DispatchLevel>()?);
        }
        if let Some(isolation) = self.isolation.as_deref() {
            spec.isolation = Some(isolation.parse::<DispatchIsolation>()?);
        }
        if let Some(wave_hint) = self.wave_hint.as_deref() {
            spec.wave_hint = Some(parse_wave_hint_positive(wave_hint)?);
        }
        if let Some(rationale) = self.rationale.as_deref() {
            let trimmed = rationale.trim();
            if trimmed.is_empty() {
                return Err("dispatch.rationale must not be empty".to_string());
            }
            spec.rationale = Some(trimmed.to_string());
        }
        let normalized = spec.into_normalized().ok_or_else(|| {
            "dispatch block cannot be empty; specify at least one dispatch field".to_string()
        })?;
        normalized.validate()?;
        Ok(Some(normalized))
    }
}

/// CLI flags for mutating or clearing `dispatch` at `manna update` time.
#[derive(Args, Debug, Clone, Default)]
pub struct UpdateDispatchArgs {
    /// Staffing intent (empty string clears it)
    #[arg(long, alias = "dispatch-intent", value_name = "INTENT")]
    pub intent: Option<String>,
    /// Replace dispatch block from JSON/YAML object (empty string or 'null' clears it)
    #[arg(long, value_name = "JSON")]
    pub dispatch: Option<String>,

    /// Clear the entire dispatch block on this issue
    #[arg(
        long = "clear-dispatch",
        conflicts_with_all = [
            "intent",
            "dispatch",
            "actor",
            "runtime",
            "tier",
            "model",
            "level",
            "isolation",
            "wave_hint",
            "rationale"
        ]
    )]
    pub clear_dispatch: bool,

    /// Dispatch actor role: builder, reviewer, operator (empty string clears it)
    #[arg(long, alias = "dispatch-actor", value_name = "ACTOR")]
    pub actor: Option<String>,

    /// Target worker runtime: codex, claude, antigravity, opencode, droid, cursor, amp (empty string clears it)
    #[arg(long, alias = "dispatch-runtime", value_name = "RUNTIME")]
    pub runtime: Option<String>,

    /// Model capability tier: flagship, fast (empty string clears it)
    #[arg(long, alias = "dispatch-tier", value_name = "TIER")]
    pub tier: Option<String>,

    /// Explicit model override (empty string clears it)
    #[arg(long, alias = "dispatch-model", value_name = "MODEL")]
    pub model: Option<String>,

    /// Reasoning/effort level: low, med, high, xhigh, max (empty string clears it)
    #[arg(long, alias = "dispatch-level", value_name = "LEVEL")]
    pub level: Option<String>,

    /// Checkout isolation mode: worktree, checkout (empty string clears it)
    #[arg(long, alias = "dispatch-isolation", value_name = "ISOLATION")]
    pub isolation: Option<String>,

    /// Minimum topological launch wave >= 1 (empty string clears it)
    #[arg(long = "wave-hint", alias = "dispatch-wave-hint", value_name = "WAVE")]
    pub wave_hint: Option<String>,

    /// Concise staffing or wave placement rationale (empty string clears it)
    #[arg(long, alias = "dispatch-rationale", value_name = "TEXT")]
    pub rationale: Option<String>,
}

impl UpdateDispatchArgs {
    pub fn has_any(&self) -> bool {
        self.clear_dispatch
            || self.intent.is_some()
            || self.dispatch.is_some()
            || self.actor.is_some()
            || self.runtime.is_some()
            || self.tier.is_some()
            || self.model.is_some()
            || self.level.is_some()
            || self.isolation.is_some()
            || self.wave_hint.is_some()
            || self.rationale.is_some()
    }

    /// True when this update tries to attach non-empty dispatch values (used to
    /// refuse attaching staffing metadata onto a dream while still permitting
    /// `--clear-dispatch`).
    pub fn sets_values(&self) -> bool {
        if self.clear_dispatch {
            return false;
        }
        if let Some(raw) = self.dispatch.as_deref() {
            let trimmed = raw.trim();
            if !trimmed.is_empty() && !trimmed.eq_ignore_ascii_case("null") {
                return true;
            }
        }
        [
            self.intent.as_deref(),
            self.actor.as_deref(),
            self.runtime.as_deref(),
            self.tier.as_deref(),
            self.model.as_deref(),
            self.level.as_deref(),
            self.isolation.as_deref(),
            self.wave_hint.as_deref(),
            self.rationale.as_deref(),
        ]
        .into_iter()
        .flatten()
        .any(|value| !value.trim().is_empty())
    }

    pub fn apply(&self, existing: Option<&DispatchSpec>) -> Result<Option<DispatchSpec>, String> {
        if !self.has_any() {
            return Ok(existing.cloned());
        }
        if self.clear_dispatch {
            return Ok(None);
        }

        let mut spec = match self.dispatch.as_deref() {
            Some(raw) => {
                let trimmed = raw.trim();
                if trimmed.is_empty() || trimmed.eq_ignore_ascii_case("null") {
                    DispatchSpec::default()
                } else {
                    parse_structured_dispatch(trimmed)?
                }
            }
            None => existing.cloned().unwrap_or_default(),
        };

        if let Some(intent) = &self.intent {
            spec.intent = (!intent.trim().is_empty()).then(|| intent.clone());
        }

        if let Some(actor) = self.actor.as_deref() {
            spec.actor = if actor.trim().is_empty() {
                None
            } else {
                Some(actor.parse::<DispatchActor>()?)
            };
        }
        if let Some(runtime) = self.runtime.as_deref() {
            spec.runtime = if runtime.trim().is_empty() {
                None
            } else {
                Some(runtime.parse::<DispatchRuntime>()?)
            };
        }
        if let Some(tier) = self.tier.as_deref() {
            spec.tier = if tier.trim().is_empty() {
                None
            } else {
                Some(tier.parse::<DispatchTier>()?)
            };
        }
        if let Some(model) = self.model.as_deref() {
            if model.trim().is_empty() {
                spec.model = None;
            } else {
                validate_model_identifier(model, "dispatch.model")?;
                spec.model = Some(model.trim().to_string());
            }
        }
        if let Some(level) = self.level.as_deref() {
            spec.level = if level.trim().is_empty() {
                None
            } else {
                Some(level.parse::<DispatchLevel>()?)
            };
        }
        if let Some(isolation) = self.isolation.as_deref() {
            spec.isolation = if isolation.trim().is_empty() {
                None
            } else {
                Some(isolation.parse::<DispatchIsolation>()?)
            };
        }
        if let Some(wave_hint) = self.wave_hint.as_deref() {
            spec.wave_hint = if wave_hint.trim().is_empty() {
                None
            } else {
                Some(parse_wave_hint_positive(wave_hint)?)
            };
        }
        if let Some(rationale) = self.rationale.as_deref() {
            spec.rationale = if rationale.trim().is_empty() {
                None
            } else {
                Some(rationale.trim().to_string())
            };
        }

        match spec.into_normalized() {
            Some(normalized) => {
                normalized.validate()?;
                Ok(Some(normalized))
            }
            None => Ok(None),
        }
    }
}

// ============================================================================
// Declarative `~/.agent-do/manna/staffing.yaml` Resolution
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ModelSource {
    Explicit,
    StaffingYaml,
    Unconfigured,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IntentSource {
    Explicit,
    Inferred,
    Default,
}

/// Effective staffing resolved for one ticket against `~/.agent-do/manna/staffing.yaml`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResolvedDispatch {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub actor: Option<DispatchActor>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub intent: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub intent_source: Option<IntentSource>,
    pub runtime: Option<DispatchRuntime>,
    pub tier: Option<DispatchTier>,
    pub model: Option<String>,
    pub model_source: Option<ModelSource>,
    pub level: Option<DispatchLevel>,
    pub isolation: Option<DispatchIsolation>,
    pub wave_hint: Option<u32>,
    pub rationale: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StaffingDefaultsConfig {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub intent: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub runtime: Option<DispatchRuntime>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tier: Option<DispatchTier>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub level: Option<DispatchLevel>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub isolation: Option<DispatchIsolation>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RuntimeTierModels {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub flagship: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fast: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RuntimeStaffingConfig {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub flagship: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fast: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tiers: Option<RuntimeTierModels>,
    #[serde(
        default,
        alias = "default_tier",
        skip_serializing_if = "Option::is_none"
    )]
    pub tier: Option<DispatchTier>,
    #[serde(
        default,
        alias = "default_level",
        skip_serializing_if = "Option::is_none"
    )]
    pub level: Option<DispatchLevel>,
    #[serde(
        default,
        alias = "default_isolation",
        skip_serializing_if = "Option::is_none"
    )]
    pub isolation: Option<DispatchIsolation>,
}

impl RuntimeStaffingConfig {
    fn resolved_flagship(&self) -> Result<Option<String>, String> {
        merge_tier_model(
            self.flagship.as_deref(),
            self.tiers
                .as_ref()
                .and_then(|tiers| tiers.flagship.as_deref()),
            "flagship",
        )
    }

    fn resolved_fast(&self) -> Result<Option<String>, String> {
        merge_tier_model(
            self.fast.as_deref(),
            self.tiers.as_ref().and_then(|tiers| tiers.fast.as_deref()),
            "fast",
        )
    }
}

fn merge_tier_model(
    direct: Option<&str>,
    nested: Option<&str>,
    label: &str,
) -> Result<Option<String>, String> {
    if let Some(value) = direct {
        validate_model_identifier(value, &format!("staffing.yaml {label}"))?;
    }
    if let Some(value) = nested {
        validate_model_identifier(value, &format!("staffing.yaml tiers.{label}"))?;
    }
    match (direct.map(str::trim), nested.map(str::trim)) {
        (Some(left), Some(right)) if left != right => Err(format!(
            "conflicting {label} models in staffing.yaml ('{left}' vs '{right}')"
        )),
        (Some(value), _) | (None, Some(value)) => Ok(Some(value.to_string())),
        (None, None) => Ok(None),
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RuntimeStaffingMap {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub codex: Option<RuntimeStaffingConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub claude: Option<RuntimeStaffingConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub antigravity: Option<RuntimeStaffingConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub opencode: Option<RuntimeStaffingConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub droid: Option<RuntimeStaffingConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cursor: Option<RuntimeStaffingConfig>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub amp: Option<RuntimeStaffingConfig>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StaffingConfigFile {
    #[serde(default = "default_staffing_version")]
    pub version: u32,
    #[serde(default)]
    pub defaults: StaffingDefaultsConfig,
    #[serde(default)]
    pub runtimes: RuntimeStaffingMap,
    #[serde(default)]
    pub intents: StaffingIntents,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IntentStaffingConfig {
    pub runtime: DispatchRuntime,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub level: Option<DispatchLevel>,
    #[serde(default)]
    pub isolation: Option<DispatchIsolation>,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub match_any: Vec<String>,
}

/// YAML declaration order is the tie breaker. Keep it even when serde_json's
/// object representation sorts keys; never classify from the JSON snapshot.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct StaffingIntents(Vec<(String, IntentStaffingConfig)>);

impl Serialize for StaffingIntents {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        use serde::ser::SerializeMap;
        let mut map = serializer.serialize_map(Some(self.0.len()))?;
        for (key, value) in &self.0 {
            map.serialize_entry(key, value)?;
        }
        map.end()
    }
}

impl<'de> Deserialize<'de> for StaffingIntents {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct IntentsVisitor;
        impl<'de> serde::de::Visitor<'de> for IntentsVisitor {
            type Value = StaffingIntents;

            fn expecting(&self, formatter: &mut std::fmt::Formatter) -> std::fmt::Result {
                formatter.write_str("an ordered mapping of staffing intents")
            }

            fn visit_map<M: serde::de::MapAccess<'de>>(
                self,
                mut map: M,
            ) -> Result<Self::Value, M::Error> {
                let mut intents = Vec::new();
                while let Some((key, value)) = map.next_entry::<String, IntentStaffingConfig>()? {
                    let key = key.trim().to_ascii_lowercase();
                    validate_intent_identifier(&key).map_err(serde::de::Error::custom)?;
                    if intents.iter().any(|(name, _)| name == &key) {
                        return Err(serde::de::Error::custom(format!(
                            "duplicate staffing intent '{key}'"
                        )));
                    }
                    intents.push((key, value));
                }
                Ok(StaffingIntents(intents))
            }
        }
        deserializer.deserialize_map(IntentsVisitor)
    }
}

impl StaffingIntents {
    fn get(&self, name: &str) -> Option<&IntentStaffingConfig> {
        self.0
            .iter()
            .find(|(key, _)| key == name)
            .map(|(_, config)| config)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct NormalizedRuntimeStaffing {
    pub model: Option<String>,
    pub flagship: Option<String>,
    pub fast: Option<String>,
    pub tier: DispatchTier,
    pub level: DispatchLevel,
    pub isolation: DispatchIsolation,
}

impl NormalizedRuntimeStaffing {
    pub fn default_model(&self, tier: DispatchTier) -> Option<&str> {
        self.model.as_deref().or_else(|| self.model_for(tier))
    }

    pub fn model_for(&self, tier: DispatchTier) -> Option<&str> {
        match tier {
            DispatchTier::Flagship => self.flagship.as_deref(),
            DispatchTier::Fast => self.fast.as_deref(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct NormalizedStaffingDefaults {
    pub default_intent: Option<String>,
    pub runtime: DispatchRuntime,
    pub tier: DispatchTier,
    pub model: Option<String>,
    pub model_source: ModelSource,
    pub level: DispatchLevel,
    pub isolation: DispatchIsolation,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct NormalizedRuntimes {
    pub codex: NormalizedRuntimeStaffing,
    pub claude: NormalizedRuntimeStaffing,
    pub antigravity: NormalizedRuntimeStaffing,
    pub opencode: NormalizedRuntimeStaffing,
    pub droid: NormalizedRuntimeStaffing,
    pub cursor: NormalizedRuntimeStaffing,
    pub amp: NormalizedRuntimeStaffing,
}

impl NormalizedRuntimes {
    pub fn get(&self, runtime: DispatchRuntime) -> &NormalizedRuntimeStaffing {
        match runtime {
            DispatchRuntime::Codex => &self.codex,
            DispatchRuntime::Claude => &self.claude,
            DispatchRuntime::Antigravity => &self.antigravity,
            DispatchRuntime::Opencode => &self.opencode,
            DispatchRuntime::Droid => &self.droid,
            DispatchRuntime::Cursor => &self.cursor,
            DispatchRuntime::Amp => &self.amp,
        }
    }
}

/// Machine-local staffing policy resolved from `~/.agent-do/manna/staffing.yaml`.
///
/// NOTE: Public snapshot keys intentionally omit `"actor"` so `manna state --json`
/// preserves the serve contract (`tests/test_manna_serve.py`) that reserves
/// top-level `"actor"` for the serve daemon's own session wrapper on un-annotated
/// boards. Per-item `dispatch` and `dispatch_resolved` carry `actor` only on rows
/// that declare a `dispatch` block.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct StaffingPolicy {
    pub path: Option<String>,
    pub present: bool,
    pub valid: bool,
    pub error: Option<String>,
    pub defaults: NormalizedStaffingDefaults,
    pub runtimes: NormalizedRuntimes,
    pub intents: StaffingIntents,
}

impl Default for StaffingPolicy {
    fn default() -> Self {
        Self::fallback(None, false, true, None)
    }
}

impl StaffingPolicy {
    fn fallback(path: Option<PathBuf>, present: bool, valid: bool, error: Option<String>) -> Self {
        let default_runtime = DispatchRuntime::Codex;
        let default_tier = DispatchTier::Flagship;
        let default_level = DispatchLevel::Max;
        let default_isolation = DispatchIsolation::Worktree;
        let empty_runtime = NormalizedRuntimeStaffing {
            model: None,
            flagship: None,
            fast: None,
            tier: default_tier,
            level: default_level,
            isolation: default_isolation,
        };
        StaffingPolicy {
            path: path.map(|value| value.to_string_lossy().into_owned()),
            present,
            valid,
            error,
            defaults: NormalizedStaffingDefaults {
                default_intent: None,
                runtime: default_runtime,
                tier: default_tier,
                model: None,
                model_source: ModelSource::Unconfigured,
                level: default_level,
                isolation: default_isolation,
            },
            runtimes: NormalizedRuntimes {
                codex: empty_runtime.clone(),
                claude: empty_runtime.clone(),
                antigravity: empty_runtime.clone(),
                opencode: empty_runtime.clone(),
                droid: empty_runtime.clone(),
                cursor: empty_runtime.clone(),
                amp: empty_runtime,
            },
            intents: StaffingIntents::default(),
        }
    }

    fn from_config(path: Option<PathBuf>, mut config: StaffingConfigFile) -> Result<Self, String> {
        if !matches!(config.version, 1 | 2 | 3) {
            return Err(format!(
                "unsupported staffing.yaml version {} (expected 1, 2 or 3)",
                config.version
            ));
        }

        let default_intent = config
            .defaults
            .intent
            .as_ref()
            .map(|value| value.trim().to_ascii_lowercase());
        if let Some(name) = default_intent.as_deref() {
            validate_intent_identifier(name)?;
            if name != "operator" && config.intents.get(name).is_none() {
                return Err(format!(
                    "staffing.yaml defaults.intent '{name}' is not configured"
                ));
            }
        }

        let base_runtime = config.defaults.runtime.unwrap_or(DispatchRuntime::Codex);
        let base_tier = config.defaults.tier.unwrap_or(DispatchTier::Flagship);
        let base_level = config.defaults.level.unwrap_or(DispatchLevel::Max);
        let base_isolation = config
            .defaults
            .isolation
            .unwrap_or(DispatchIsolation::Worktree);

        let normalize_runtime =
            |entry: Option<&RuntimeStaffingConfig>| -> Result<NormalizedRuntimeStaffing, String> {
                match entry {
                    Some(cfg) => Ok(NormalizedRuntimeStaffing {
                        model: normalized_model(cfg.model.as_deref())?,
                        flagship: cfg.resolved_flagship()?,
                        fast: cfg.resolved_fast()?,
                        tier: cfg.tier.unwrap_or(base_tier),
                        level: cfg.level.unwrap_or(base_level),
                        isolation: cfg.isolation.unwrap_or(base_isolation),
                    }),
                    None => Ok(NormalizedRuntimeStaffing {
                        model: None,
                        flagship: None,
                        fast: None,
                        tier: base_tier,
                        level: base_level,
                        isolation: base_isolation,
                    }),
                }
            };

        let runtimes = NormalizedRuntimes {
            codex: normalize_runtime(config.runtimes.codex.as_ref())?,
            claude: normalize_runtime(config.runtimes.claude.as_ref())?,
            antigravity: normalize_runtime(config.runtimes.antigravity.as_ref())?,
            opencode: normalize_runtime(config.runtimes.opencode.as_ref())?,
            droid: normalize_runtime(config.runtimes.droid.as_ref())?,
            cursor: normalize_runtime(config.runtimes.cursor.as_ref())?,
            amp: normalize_runtime(config.runtimes.amp.as_ref())?,
        };

        for (_, intent) in &mut config.intents.0 {
            let runtime = runtimes.get(intent.runtime);
            intent.model = normalized_model(intent.model.as_deref())?
                .or_else(|| runtime.default_model(runtime.tier).map(str::to_string));
            intent.level = Some(intent.level.unwrap_or(runtime.level));
            intent.isolation = Some(intent.isolation.unwrap_or(runtime.isolation));
            intent.match_any = intent
                .match_any
                .iter()
                .map(|cue| cue.trim().to_ascii_lowercase())
                .filter(|cue| !cue.is_empty())
                .collect();
        }

        let default_rt = runtimes.get(base_runtime);
        let effective_default_tier = config.defaults.tier.unwrap_or(default_rt.tier);
        let effective_default_level = config.defaults.level.unwrap_or(default_rt.level);
        let effective_default_isolation = config.defaults.isolation.unwrap_or(default_rt.isolation);
        let default_model = default_rt
            .default_model(effective_default_tier)
            .map(str::to_string);
        let model_source = if default_model.is_some() {
            ModelSource::StaffingYaml
        } else {
            ModelSource::Unconfigured
        };

        Ok(StaffingPolicy {
            path: path.map(|value| value.to_string_lossy().into_owned()),
            present: true,
            valid: true,
            error: None,
            defaults: NormalizedStaffingDefaults {
                default_intent,
                runtime: base_runtime,
                tier: effective_default_tier,
                model: default_model,
                model_source,
                level: effective_default_level,
                isolation: effective_default_isolation,
            },
            runtimes,
            intents: config.intents,
        })
    }

    /// Resolve authored fields without persisting machine-local recommendations.
    pub fn resolve(&self, dispatch: &DispatchSpec) -> ResolvedDispatch {
        let actor = Some(dispatch.actor.unwrap_or(DispatchActor::Builder));
        let intent = dispatch.intent.as_deref();
        let has_harness = dispatch.runtime.is_some()
            || dispatch.tier.is_some()
            || dispatch.model.is_some()
            || dispatch.level.is_some()
            || dispatch.isolation.is_some();
        if !has_harness
            && ((actor == Some(DispatchActor::Operator) && intent.is_none())
                || intent == Some("operator"))
        {
            return Self::operator(actor, IntentSource::Explicit, dispatch);
        }

        let seed = intent.and_then(|name| self.intents.get(name));
        let runtime = dispatch
            .runtime
            .or_else(|| seed.map(|cfg| cfg.runtime))
            .or_else(|| intent.and_then(builtin_intent_runtime))
            .unwrap_or(self.defaults.runtime);
        let rt_cfg = self.runtimes.get(runtime);
        // A runtime override resets model selection to that lab. Other seeded
        // intent fields remain in force unless their own explicit flag wins.
        let level = dispatch
            .level
            .or_else(|| seed.and_then(|cfg| cfg.level))
            .unwrap_or(rt_cfg.level);
        let isolation = dispatch
            .isolation
            .or_else(|| seed.and_then(|cfg| cfg.isolation))
            .unwrap_or(rt_cfg.isolation);
        let effective_tier = dispatch.tier.unwrap_or(rt_cfg.tier);
        let (tier, model, model_source) = if let Some(model) = &dispatch.model {
            (
                dispatch.tier,
                Some(model.clone()),
                Some(ModelSource::Explicit),
            )
        } else {
            let configured = seed
                .filter(|_| dispatch.runtime.is_none() && dispatch.tier.is_none())
                .and_then(|cfg| cfg.model.as_deref())
                .or_else(|| rt_cfg.default_model(effective_tier));
            (
                Some(effective_tier),
                configured.map(str::to_string),
                Some(if configured.is_some() {
                    ModelSource::StaffingYaml
                } else {
                    ModelSource::Unconfigured
                }),
            )
        };
        ResolvedDispatch {
            actor,
            intent: dispatch.intent.clone(),
            intent_source: intent.map(|_| IntentSource::Explicit),
            runtime: Some(runtime),
            tier,
            model,
            model_source,
            level: Some(level),
            isolation: Some(isolation),
            wave_hint: dispatch.wave_hint,
            rationale: dispatch.rationale.clone(),
        }
    }

    fn operator(
        actor: Option<DispatchActor>,
        source: IntentSource,
        dispatch: &DispatchSpec,
    ) -> ResolvedDispatch {
        ResolvedDispatch {
            actor,
            intent: Some("operator".to_string()),
            intent_source: Some(source),
            runtime: None,
            tier: None,
            model: None,
            model_source: None,
            level: None,
            isolation: None,
            wave_hint: dispatch.wave_hint,
            rationale: dispatch.rationale.clone(),
        }
    }

    pub fn resolve_optional(&self, dispatch: Option<&DispatchSpec>) -> Option<ResolvedDispatch> {
        dispatch.map(|spec| self.resolve(spec))
    }

    /// The hash a catalog staffing recommendation must carry to be used:
    /// the steward catalog's per-row content hash. A recommendation made
    /// for older text is ignored and cue scoring answers instead.
    pub fn issue_classification_hash(&self, issue: &Issue) -> String {
        crate::steward::item_content_hash(issue)
    }

    /// Shared read-time policy for show/list/state. State already derives the
    /// decision and track eligibility, so it passes those facts directly.
    pub fn resolve_issue(
        &self,
        issue: &Issue,
        decision: bool,
        claimable_track: bool,
    ) -> Option<ResolvedDispatch> {
        self.resolve_issue_cached(issue, decision, claimable_track, None)
    }

    pub fn resolve_issue_cached(
        &self,
        issue: &Issue,
        decision: bool,
        claimable_track: bool,
        cache: Option<&StaffingClassificationCache>,
    ) -> Option<ResolvedDispatch> {
        if let Some(dispatch) = &issue.dispatch {
            return Some(self.resolve(dispatch));
        }
        if issue.status == IssueStatus::Done
            || !(issue.issue_type == IssueType::Item
                || (issue.issue_type == IssueType::Track && claimable_track))
            || !self.present
            || !self.valid
            || self.intents.0.is_empty()
        {
            return None;
        }
        let title = issue.title.trim().to_ascii_lowercase();
        if decision || crate::steward::is_structural_operator_title(&issue.title) {
            return Some(Self::operator(
                None,
                IntentSource::Inferred,
                &DispatchSpec::default(),
            ));
        }
        if let Some(entry) = cache.and_then(|c| c.items.get(&issue.id)) {
            if entry.hash == self.issue_classification_hash(issue) {
                let cached_intent = entry.intent.trim().to_ascii_lowercase();
                let rationale = entry
                    .rationale
                    .as_deref()
                    .map(str::trim)
                    .filter(|v| !v.is_empty())
                    .map(str::to_string);
                if cached_intent == "operator" {
                    return Some(Self::operator(
                        None,
                        IntentSource::Inferred,
                        &DispatchSpec {
                            rationale,
                            ..DispatchSpec::default()
                        },
                    ));
                }
                if self.intents.get(&cached_intent).is_some() {
                    let mut resolved = self.resolve(&DispatchSpec {
                        intent: Some(cached_intent),
                        rationale,
                        ..DispatchSpec::default()
                    });
                    resolved.actor = None;
                    resolved.intent_source = Some(IntentSource::Inferred);
                    return Some(resolved);
                }
            }
        }
        let description = issue
            .description
            .as_deref()
            .unwrap_or("")
            .to_ascii_lowercase();
        let mut best = None;
        let mut best_score = 0;
        for (name, config) in &self.intents.0 {
            let score: usize = config
                .match_any
                .iter()
                .map(|cue| {
                    2 * usize::from(matches_cue(&title, cue))
                        + usize::from(matches_cue(&description, cue))
                })
                .sum();
            // Strict > keeps the first declared intent on equal scores.
            if score > best_score {
                best_score = score;
                best = Some(name);
            }
        }
        let (intent, source) = match best {
            Some(name) => (name, IntentSource::Inferred),
            None => (
                self.defaults.default_intent.as_ref()?,
                IntentSource::Default,
            ),
        };
        let mut resolved = self.resolve(&DispatchSpec {
            intent: Some(intent.clone()),
            ..DispatchSpec::default()
        });
        // This is a recommendation, never authored actor metadata. The serve
        // public contract forbids actor anywhere on an un-annotated board.
        resolved.actor = None;
        resolved.intent_source = Some(source);
        Some(resolved)
    }

    pub fn resolve_on_board(
        &self,
        issue: &Issue,
        issues: &[Issue],
        markers: &[String],
    ) -> Option<ResolvedDispatch> {
        self.resolve_on_board_cached(issue, issues, markers, None)
    }

    pub fn resolve_on_board_cached(
        &self,
        issue: &Issue,
        issues: &[Issue],
        markers: &[String],
        cache: Option<&StaffingClassificationCache>,
    ) -> Option<ResolvedDispatch> {
        let claimable_track = crate::track::is_dispatchable_track(issue) && {
            let children = crate::track::track_children(issues, issue, &[], markers);
            (children.next.is_some() || (children.total > 0 && children.open == 0))
                && issue.blocked_by.iter().all(|id| {
                    issues
                        .iter()
                        .any(|row| &row.id == id && row.status == IssueStatus::Done)
                })
        };
        self.resolve_issue_cached(
            issue,
            crate::state::is_decision(&issue.title, markers),
            claimable_track,
            cache,
        )
    }

    pub fn snapshot_value(&self) -> Value {
        serde_json::to_value(self).unwrap_or(Value::Null)
    }
}

fn normalized_model(value: Option<&str>) -> Result<Option<String>, String> {
    value
        .map(|value| {
            validate_model_identifier(value, "staffing.yaml model")?;
            Ok(value.trim().to_string())
        })
        .transpose()
}

fn builtin_intent_runtime(intent: &str) -> Option<DispatchRuntime> {
    match intent {
        "engineering" | "verification" | "audit" | "spec_audit" | "systems_math" => {
            Some(DispatchRuntime::Codex)
        }
        "surface_and_sweep" | "corpus_synthesis" | "data_arch" | "design" | "fast_code_ui"
        | "corpus_audit" => Some(DispatchRuntime::Antigravity),
        "product_ux" | "editorial" | "feature" | "architecture" | "editorial_prose" => {
            Some(DispatchRuntime::Claude)
        }
        _ => None,
    }
}

/// One row's staffing recommendation from `.manna/steward.json`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct StaffingClassificationEntry {
    pub hash: String,
    pub intent: String,
    pub rationale: Option<String>,
}

/// Staffing recommendations read from the git-tracked steward catalog.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct StaffingClassificationCache {
    pub items: HashMap<String, StaffingClassificationEntry>,
}

impl StaffingClassificationCache {
    pub fn from_catalog(catalog: Option<&crate::steward::StewardCatalog>) -> Self {
        let Some(catalog) = catalog else {
            return StaffingClassificationCache::default();
        };
        let items = catalog
            .items
            .iter()
            .filter_map(|(id, item)| {
                let staffing = item.staffing.as_ref()?;
                (!staffing.intent.trim().is_empty()).then(|| {
                    (
                        id.clone(),
                        StaffingClassificationEntry {
                            hash: item.content_hash.clone(),
                            intent: staffing.intent.clone(),
                            rationale: staffing.rationale.clone(),
                        },
                    )
                })
            })
            .collect();
        StaffingClassificationCache { items }
    }
}

pub fn load_classification_cache(root: &Path) -> StaffingClassificationCache {
    StaffingClassificationCache::from_catalog(crate::steward::load_catalog(root).catalog())
}

impl StaffingPolicy {
    pub fn has_cached_classification(
        &self,
        issue: &Issue,
        cache: &StaffingClassificationCache,
    ) -> bool {
        let Some(entry) = cache.items.get(&issue.id) else {
            return false;
        };
        if entry.hash != self.issue_classification_hash(issue) {
            return false;
        }
        let cached_intent = entry.intent.trim().to_ascii_lowercase();
        cached_intent == "operator" || self.intents.get(&cached_intent).is_some()
    }
}

fn matches_cue(text: &str, cue: &str) -> bool {
    if cue.is_empty() {
        return false;
    }
    if let Some(stem) = cue
        .strip_suffix('*')
        .filter(|stem| !stem.is_empty() && stem.bytes().all(|ch| ch.is_ascii_alphanumeric()))
    {
        return text
            .split(|ch: char| !ch.is_ascii_alphanumeric())
            .any(|word| word.starts_with(stem));
    }
    if cue.bytes().all(|ch| ch.is_ascii_alphanumeric()) {
        text.split(|ch: char| !ch.is_ascii_alphanumeric())
            .any(|word| word == cue)
    } else {
        text.contains(cue)
    }
}

pub fn agent_do_home() -> Option<PathBuf> {
    std::env::var_os("AGENT_DO_HOME")
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("HOME")
                .filter(|value| !value.is_empty())
                .map(|home| PathBuf::from(home).join(".agent-do"))
        })
}

pub fn staffing_yaml_path() -> Option<PathBuf> {
    agent_do_home().map(|home| home.join("manna").join("staffing.yaml"))
}

pub fn load_staffing_policy() -> StaffingPolicy {
    load_staffing_policy_from_path(staffing_yaml_path())
}

pub fn load_staffing_policy_from_path(path: Option<PathBuf>) -> StaffingPolicy {
    let Some(path) = path else {
        return StaffingPolicy::fallback(None, false, true, None);
    };
    if !path.exists() {
        return StaffingPolicy::fallback(Some(path), false, true, None);
    }
    let text = match fs::read_to_string(&path) {
        Ok(text) => text,
        Err(error) => {
            return StaffingPolicy::fallback(
                Some(path.clone()),
                true,
                false,
                Some(format!("failed to read {}: {error}", path.display())),
            );
        }
    };
    if text.trim().is_empty() {
        return StaffingPolicy::from_config(
            Some(path.clone()),
            StaffingConfigFile {
                version: STAFFING_VERSION,
                defaults: StaffingDefaultsConfig::default(),
                runtimes: RuntimeStaffingMap::default(),
                intents: StaffingIntents::default(),
            },
        )
        .unwrap_or_else(|error| StaffingPolicy::fallback(Some(path), true, false, Some(error)));
    }
    let parsed: StaffingConfigFile = match serde_yaml::from_str(&text) {
        Ok(parsed) => parsed,
        Err(error) => {
            return StaffingPolicy::fallback(
                Some(path.clone()),
                true,
                false,
                Some(format!("invalid {}: {error}", path.display())),
            );
        }
    };
    StaffingPolicy::from_config(Some(path.clone()), parsed)
        .unwrap_or_else(|error| StaffingPolicy::fallback(Some(path), true, false, Some(error)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    fn policy(yaml: &str) -> StaffingPolicy {
        StaffingPolicy::from_config(None, serde_yaml::from_str(yaml).unwrap()).unwrap()
    }

    #[test]
    fn v2_normalizes_intents_and_resolves_defaults_and_manual_tiers() {
        let config = policy(
            r#"
version: 2
defaults: {intent: zeta}
runtimes:
  claude: {model: runtime-claude, level: high, isolation: checkout}
  codex: {flagship: tier-codex, fast: fast-codex, level: xhigh}
intents:
  zeta: {runtime: claude, match_any: [" Seed ", "deserializ*"]}
  alpha: {runtime: codex, model: intent-codex, level: max}
"#,
        );
        assert_eq!(config.intents.0[0].0, "zeta");
        let normalized = config.snapshot_value();
        assert_eq!(normalized["intents"]["zeta"]["model"], "runtime-claude");
        assert_eq!(normalized["intents"]["zeta"]["level"], "high");
        assert_eq!(normalized["intents"]["zeta"]["isolation"], "checkout");
        let row = Issue::new("mn-aaaaaa".into(), "Unmatched work".into()).unwrap();
        let resolved = config.resolve_issue(&row, false, false).unwrap();
        assert_eq!(resolved.intent_source, Some(IntentSource::Default));
        assert_eq!(resolved.runtime, Some(DispatchRuntime::Claude));
        assert_eq!(resolved.model.as_deref(), Some("runtime-claude"));
        assert_eq!(resolved.isolation, Some(DispatchIsolation::Checkout));
        let resolved = config.resolve(&DispatchSpec {
            intent: Some("alpha".into()),
            tier: Some(DispatchTier::Fast),
            ..DispatchSpec::default()
        });
        assert_eq!(resolved.model.as_deref(), Some("fast-codex"));
        assert_eq!(resolved.level, Some(DispatchLevel::Max));
        let cfg = policy(
            "version: 2\nruntimes:\n  codex: {model: canonical, flagship: old, fast: fast}\n",
        );
        assert_eq!(
            cfg.resolve(&DispatchSpec::default()).model.as_deref(),
            Some("canonical")
        );
    }

    #[test]
    fn v2_order_is_declaration_order_and_cues_are_bounded() {
        for (text, cue, expected) in [
            ("seed file", "seed", true),
            ("seeds", "seed", false),
            ("exceed", "seed", false),
            ("reseed", "seed", false),
            ("seeds", "seed*", true),
            ("reseed", "seed*", false),
            ("deserialization", "deserializ*", true),
            ("deserialize", "deserializ", false),
            ("[security] boundary", "[security]", true),
            ("a cross-repo change", "cross-repo", true),
            ("menu bar window", "menu bar", true),
            ("rust", "", false),
        ] {
            assert_eq!(matches_cue(text, cue), expected, "{text} / {cue}");
        }
        let cfg = policy(
            r#"
version: 2
intents:
  zeta: {runtime: claude, match_any: [seed]}
  alpha: {runtime: codex, match_any: [seed]}
"#,
        );
        let row = Issue::new("mn-aaaaaa".into(), "Seed file".into()).unwrap();
        assert_eq!(
            cfg.resolve_issue(&row, false, false)
                .unwrap()
                .intent
                .as_deref(),
            Some("zeta")
        );
        let no_match = Issue::new("mn-aaaaaa".into(), "Unmatched".into()).unwrap();
        assert!(cfg.resolve_issue(&no_match, false, false).is_none());
        let human = policy(
            "version: 2\ndefaults: {intent: operator}\nintents:\n  zeta: {runtime: claude}\n",
        );
        let resolved = human.resolve_issue(&no_match, false, false).unwrap();
        assert_eq!(resolved.intent.as_deref(), Some("operator"));
        assert_eq!(resolved.intent_source, Some(IntentSource::Default));
        assert!(resolved.runtime.is_none());
        assert!(resolved.actor.is_none());
    }

    #[test]
    fn v2_invalid_policies_fail_closed() {
        for yaml in [
            "version: 2\ndefaults: {intent: missing}\n",
            "version: 2\nintents:\n  bad.key: {runtime: codex}\n",
            "version: 2\nintents:\n  audit: {runtime: codex}\n  AUDIT: {runtime: claude}\n",
            "version: 2\nintents:\n  audit: {runtime: unknown}\n",
            "version: 2\nintents:\n  audit: {runtime: codex, model: ''}\n",
            "version: 2\nruntimes:\n  codex: {model: ''}\n",
            "version: 2\nintents:\n  audit: {runtime: codex, typo: true}\n",
        ] {
            let temp = TempDir::new().unwrap();
            let path = temp.path().join("staffing.yaml");
            fs::write(&path, yaml).unwrap();
            let cfg = load_staffing_policy_from_path(Some(path));
            assert!(!cfg.valid, "{yaml}");
            assert!(cfg.error.is_some());
            assert!(cfg
                .resolve_issue(
                    &Issue::new("mn-aaaaaa".into(), "[SECURITY] audit".into()).unwrap(),
                    false,
                    false
                )
                .is_none());
        }
    }

    #[test]
    fn cli_parsers_accept_canonical_values_and_reject_typos() {
        assert_eq!(
            "builder".parse::<DispatchActor>().unwrap(),
            DispatchActor::Builder
        );
        assert_eq!(
            "reviewer".parse::<DispatchActor>().unwrap(),
            DispatchActor::Reviewer
        );
        assert_eq!(
            "operator".parse::<DispatchActor>().unwrap(),
            DispatchActor::Operator
        );
        assert!("lead".parse::<DispatchActor>().is_err());

        assert_eq!(
            "codex".parse::<DispatchRuntime>().unwrap(),
            DispatchRuntime::Codex
        );
        assert_eq!(
            "claude".parse::<DispatchRuntime>().unwrap(),
            DispatchRuntime::Claude
        );
        assert_eq!(
            "antigravity".parse::<DispatchRuntime>().unwrap(),
            DispatchRuntime::Antigravity
        );
        assert_eq!(
            "agy".parse::<DispatchRuntime>().unwrap(),
            DispatchRuntime::Antigravity
        );
        assert_eq!(
            "opencode".parse::<DispatchRuntime>().unwrap(),
            DispatchRuntime::Opencode
        );
        assert!("unknown".parse::<DispatchRuntime>().is_err());

        assert_eq!(
            "flagship".parse::<DispatchTier>().unwrap(),
            DispatchTier::Flagship
        );
        assert_eq!("fast".parse::<DispatchTier>().unwrap(), DispatchTier::Fast);
        assert!("flaghsip".parse::<DispatchTier>().is_err());

        assert_eq!("low".parse::<DispatchLevel>().unwrap(), DispatchLevel::Low);
        assert_eq!("med".parse::<DispatchLevel>().unwrap(), DispatchLevel::Med);
        assert_eq!(
            "medium".parse::<DispatchLevel>().unwrap(),
            DispatchLevel::Med
        );
        assert_eq!(
            "high".parse::<DispatchLevel>().unwrap(),
            DispatchLevel::High
        );
        assert_eq!(
            "xhigh".parse::<DispatchLevel>().unwrap(),
            DispatchLevel::Xhigh
        );
        assert_eq!("max".parse::<DispatchLevel>().unwrap(), DispatchLevel::Max);
        assert!("ultra".parse::<DispatchLevel>().is_err());

        assert_eq!(
            "worktree".parse::<DispatchIsolation>().unwrap(),
            DispatchIsolation::Worktree
        );
        assert_eq!(
            "checkout".parse::<DispatchIsolation>().unwrap(),
            DispatchIsolation::Checkout
        );
        assert!("container".parse::<DispatchIsolation>().is_err());
    }

    #[test]
    fn staffing_yaml_resolves_tiers_and_explicit_model_overrides() {
        let temp = TempDir::new().unwrap();
        let path = temp.path().join("staffing.yaml");
        fs::write(
            &path,
            r#"
version: 1
defaults:
  runtime: codex
  tier: flagship
  level: max
  isolation: worktree
runtimes:
  codex:
    flagship: gpt-6-astra
    fast: gpt-5.6-luna
  claude:
    flagship: claude-fable-5-1
    fast: claude-sonnet-5
    level: xhigh
  antigravity:
    tiers:
      flagship: gemini-4-carbon-high
      fast: gemini-3-flash
    level: high
"#,
        )
        .unwrap();

        let policy = load_staffing_policy_from_path(Some(path));
        assert!(policy.present);
        assert!(policy.valid);
        assert_eq!(policy.defaults.model.as_deref(), Some("gpt-6-astra"));
        assert_eq!(policy.defaults.model_source, ModelSource::StaffingYaml);

        // Tier-backed Claude builder inherits Claude's per-runtime xhigh level.
        let claude_fast = DispatchSpec {
            runtime: Some(DispatchRuntime::Claude),
            tier: Some(DispatchTier::Fast),
            wave_hint: Some(2),
            rationale: Some("Fast follow-up".to_string()),
            ..DispatchSpec::default()
        };
        let resolved = policy.resolve(&claude_fast);
        assert_eq!(resolved.actor, Some(DispatchActor::Builder));
        assert_eq!(resolved.runtime, Some(DispatchRuntime::Claude));
        assert_eq!(resolved.tier, Some(DispatchTier::Fast));
        assert_eq!(resolved.model.as_deref(), Some("claude-sonnet-5"));
        assert_eq!(resolved.model_source, Some(ModelSource::StaffingYaml));
        assert_eq!(resolved.level, Some(DispatchLevel::Xhigh));
        assert_eq!(resolved.isolation, Some(DispatchIsolation::Worktree));
        assert_eq!(resolved.wave_hint, Some(2));

        // Explicit model override beats tier model while preserving level/isolation.
        let explicit = DispatchSpec {
            actor: Some(DispatchActor::Reviewer),
            runtime: Some(DispatchRuntime::Antigravity),
            model: Some("gemini-custom-preview".to_string()),
            isolation: Some(DispatchIsolation::Checkout),
            ..DispatchSpec::default()
        };
        let resolved_explicit = policy.resolve(&explicit);
        assert_eq!(resolved_explicit.actor, Some(DispatchActor::Reviewer));
        assert_eq!(
            resolved_explicit.runtime,
            Some(DispatchRuntime::Antigravity)
        );
        assert_eq!(resolved_explicit.tier, None);
        assert_eq!(
            resolved_explicit.model.as_deref(),
            Some("gemini-custom-preview")
        );
        assert_eq!(resolved_explicit.model_source, Some(ModelSource::Explicit));
        assert_eq!(resolved_explicit.level, Some(DispatchLevel::High));
        assert_eq!(
            resolved_explicit.isolation,
            Some(DispatchIsolation::Checkout)
        );

        // Operator ticket without worker fields stays human-only.
        let operator = DispatchSpec {
            actor: Some(DispatchActor::Operator),
            rationale: Some("Operator live verification".to_string()),
            ..DispatchSpec::default()
        };
        let resolved_op = policy.resolve(&operator);
        assert_eq!(resolved_op.actor, Some(DispatchActor::Operator));
        assert_eq!(resolved_op.runtime, None);
        assert_eq!(resolved_op.model, None);
        assert_eq!(resolved_op.isolation, None);
    }

    #[test]
    fn update_patch_clears_individual_fields_and_collapses_empty_spec() {
        let initial = CreateDispatchArgs {
            actor: Some("builder".to_string()),
            runtime: Some("codex".to_string()),
            tier: Some("flagship".to_string()),
            wave_hint: Some("2".to_string()),
            ..CreateDispatchArgs::default()
        }
        .build()
        .unwrap()
        .unwrap();

        let partial_clear = UpdateDispatchArgs {
            wave_hint: Some(String::new()),
            runtime: Some("claude".to_string()),
            ..UpdateDispatchArgs::default()
        };
        let updated = partial_clear.apply(Some(&initial)).unwrap().unwrap();
        assert_eq!(updated.runtime, Some(DispatchRuntime::Claude));
        assert_eq!(updated.wave_hint, None);
        assert_eq!(updated.tier, Some(DispatchTier::Flagship));

        let clear_remaining = UpdateDispatchArgs {
            actor: Some(String::new()),
            runtime: Some(String::new()),
            tier: Some(String::new()),
            ..UpdateDispatchArgs::default()
        };
        assert_eq!(clear_remaining.apply(Some(&updated)).unwrap(), None);
    }

    #[test]
    fn catalog_staffing_overrides_cues_and_invalidates_on_text_change() {
        use crate::steward::{
            catalog_path, CatalogItem, CatalogStaffing, Footprint, Priority, Readiness,
            StewardCatalog, WorkKind,
        };
        let board = TempDir::new().unwrap();
        fs::create_dir_all(board.path().join(".manna")).unwrap();
        let cfg = policy(
            r#"
version: 3
defaults: {intent: systems_math}
runtimes:
  codex: {model: gpt-6-astra, level: high}
  claude: {model: claude-opus-5-5, level: high}
  antigravity: {model: gemini-4-neon, level: high}
intents:
  fast_code_ui: {runtime: antigravity, description: "Visual polish and dense grids", match_any: ["design:"]}
  systems_math: {runtime: codex, description: "Daemon and native harness invariants"}
"#,
        );
        let mut issue = Issue::new(
            "mn-523f53".into(),
            "Supervisor: prove native control for Codex, Claude and Antigravity".into(),
        )
        .unwrap();
        issue.description = Some("Governing design: SUPERVISOR-MASTER-PRODUCT-DESIGN.".into());

        // Without a catalog row, substring cue "design:" would pick fast_code_ui.
        assert_eq!(
            cfg.resolve_issue(&issue, false, false)
                .unwrap()
                .intent
                .as_deref(),
            Some("fast_code_ui")
        );
        assert!(load_classification_cache(board.path()).items.is_empty());

        // Write the git-tracked catalog row the intake would write.
        let mut catalog = StewardCatalog::empty();
        catalog.items.insert(
            issue.id.clone(),
            CatalogItem {
                content_hash: cfg.issue_classification_hash(&issue),
                author_family: None,
                codebase_hash: None,
                codebase_paths: None,
                steward_revised_from: None,
                steward_revised_to: None,
                work_kind: WorkKind::Build,
                display_title: "Prove native control".into(),
                summary: "Proves native harness control.".into(),
                priority: Priority::P1,
                circuit: String::new(),
                footprint: Footprint::default(),
                readiness: Readiness::Ready,
                staffing: Some(CatalogStaffing {
                    intent: "systems_math".into(),
                    actor: Some("builder".into()),
                    runtime: Some("codex".into()),
                    tier: Some("flagship".into()),
                    level: Some("high".into()),
                    rationale: Some(
                        "Probes native harness runtime and follow-up invariants.".into(),
                    ),
                }),
                findings: Vec::new(),
                model: None,
                updated_at: None,
            },
        );
        fs::write(
            catalog_path(board.path()),
            catalog.to_canonical_json().unwrap(),
        )
        .unwrap();

        let loaded = load_classification_cache(board.path());
        assert!(cfg.has_cached_classification(&issue, &loaded));
        let resolved = cfg
            .resolve_issue_cached(&issue, false, false, Some(&loaded))
            .unwrap();
        assert_eq!(resolved.intent.as_deref(), Some("systems_math"));
        assert_eq!(resolved.intent_source, Some(IntentSource::Inferred));
        assert_eq!(resolved.runtime, Some(DispatchRuntime::Codex));
        assert_eq!(resolved.model.as_deref(), Some("gpt-6-astra"));
        assert_eq!(resolved.level, Some(DispatchLevel::High));
        assert_eq!(
            resolved.rationale.as_deref(),
            Some("Probes native harness runtime and follow-up invariants.")
        );
        assert!(resolved.actor.is_none());

        // Mutating the issue title invalidates the content hash cleanly.
        issue.title.push_str(" (revised)");
        assert!(!cfg.has_cached_classification(&issue, &loaded));
        let after_edit = cfg
            .resolve_issue_cached(&issue, false, false, Some(&loaded))
            .unwrap();
        assert_eq!(after_edit.intent.as_deref(), Some("fast_code_ui"));
    }

    #[test]
    fn invalid_staffing_yaml_surfaces_error_without_panicking() {
        let temp = TempDir::new().unwrap();
        let path = temp.path().join("staffing.yaml");
        fs::write(&path, "version: 99\n").unwrap();
        let policy = load_staffing_policy_from_path(Some(path));
        assert!(policy.present);
        assert!(!policy.valid);
        assert!(policy
            .error
            .as_deref()
            .unwrap()
            .contains("unsupported staffing.yaml version 99"));
    }
}
