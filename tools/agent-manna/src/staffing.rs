//! Per-ticket dispatch staffing metadata and declarative `~/.agent-do/manna/staffing.yaml`
//! tier-to-model resolution.
//!
//! Tickets store intent (`actor`, `runtime`, `tier` or explicit `model` override,
//! `level`, `isolation`, `wave_hint`, `rationale`), never machine-resolved tier
//! models. `~/.agent-do/manna/staffing.yaml` maps `(runtime, tier)` to current
//! model identifiers at read time so Holy Board and Watchtower pre-select
//! per-ticket models and launch waves without hardcoded model rot.

use std::fs;
use std::path::PathBuf;
use std::str::FromStr;

use clap::Args;
use serde::{Deserialize, Serialize};
use serde_json::Value;

const STAFFING_VERSION: u32 = 1;
const MAX_MODEL_LEN: usize = 200;
const MAX_RATIONALE_LEN: usize = 2000;

fn default_staffing_version() -> u32 {
    STAFFING_VERSION
}

/// Who performs a dispatched ticket. Watchtower's Launch Wave pre-flight starts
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
}

impl std::fmt::Display for DispatchRuntime {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DispatchRuntime::Codex => write!(f, "codex"),
            DispatchRuntime::Claude => write!(f, "claude"),
            DispatchRuntime::Antigravity => write!(f, "antigravity"),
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
            _ => Err(format!(
                "Invalid dispatch runtime '{}'. Valid options: codex, claude, antigravity",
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
        self.actor.is_none()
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
        return Err("Invalid --dispatch payload: expected a non-empty JSON or YAML mapping".to_string());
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
    /// Structured dispatch staffing block as JSON or YAML object
    #[arg(long, value_name = "JSON")]
    pub dispatch: Option<String>,

    /// Dispatch actor role (builder, reviewer, operator)
    #[arg(long, alias = "dispatch-actor", value_name = "ACTOR")]
    pub actor: Option<String>,

    /// Target worker runtime (codex, claude, antigravity)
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
        self.dispatch.is_some()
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
    /// Replace dispatch block from JSON/YAML object (empty string or 'null' clears it)
    #[arg(long, value_name = "JSON")]
    pub dispatch: Option<String>,

    /// Clear the entire dispatch block on this issue
    #[arg(
        long = "clear-dispatch",
        conflicts_with_all = [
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

    /// Target worker runtime: codex, claude, antigravity (empty string clears it)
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

/// Effective staffing resolved for one ticket against `~/.agent-do/manna/staffing.yaml`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResolvedDispatch {
    pub actor: DispatchActor,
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
            self.tiers.as_ref().and_then(|tiers| tiers.flagship.as_deref()),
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
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct NormalizedRuntimeStaffing {
    pub flagship: Option<String>,
    pub fast: Option<String>,
    pub tier: DispatchTier,
    pub level: DispatchLevel,
    pub isolation: DispatchIsolation,
}

impl NormalizedRuntimeStaffing {
    pub fn model_for(&self, tier: DispatchTier) -> Option<&str> {
        match tier {
            DispatchTier::Flagship => self.flagship.as_deref(),
            DispatchTier::Fast => self.fast.as_deref(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct NormalizedStaffingDefaults {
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
}

impl NormalizedRuntimes {
    pub fn get(&self, runtime: DispatchRuntime) -> &NormalizedRuntimeStaffing {
        match runtime {
            DispatchRuntime::Codex => &self.codex,
            DispatchRuntime::Claude => &self.claude,
            DispatchRuntime::Antigravity => &self.antigravity,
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
}

impl Default for StaffingPolicy {
    fn default() -> Self {
        Self::fallback(None, false, true, None)
    }
}

impl StaffingPolicy {
    fn fallback(
        path: Option<PathBuf>,
        present: bool,
        valid: bool,
        error: Option<String>,
    ) -> Self {
        let default_runtime = DispatchRuntime::Codex;
        let default_tier = DispatchTier::Flagship;
        let default_level = DispatchLevel::Max;
        let default_isolation = DispatchIsolation::Worktree;
        let empty_runtime = NormalizedRuntimeStaffing {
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
                antigravity: empty_runtime,
            },
        }
    }

    fn from_config(path: Option<PathBuf>, config: StaffingConfigFile) -> Result<Self, String> {
        if config.version != STAFFING_VERSION {
            return Err(format!(
                "unsupported staffing.yaml version {} (expected {})",
                config.version, STAFFING_VERSION
            ));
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
                        flagship: cfg.resolved_flagship()?,
                        fast: cfg.resolved_fast()?,
                        tier: cfg.tier.unwrap_or(base_tier),
                        level: cfg.level.unwrap_or(base_level),
                        isolation: cfg.isolation.unwrap_or(base_isolation),
                    }),
                    None => Ok(NormalizedRuntimeStaffing {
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
        };

        let default_rt = runtimes.get(base_runtime);
        let effective_default_tier = config.defaults.tier.unwrap_or(default_rt.tier);
        let effective_default_level = config.defaults.level.unwrap_or(default_rt.level);
        let effective_default_isolation =
            config.defaults.isolation.unwrap_or(default_rt.isolation);
        let default_model = default_rt
            .model_for(effective_default_tier)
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
                runtime: base_runtime,
                tier: effective_default_tier,
                model: default_model,
                model_source,
                level: effective_default_level,
                isolation: effective_default_isolation,
            },
            runtimes,
        })
    }

    /// Resolve a ticket's `DispatchSpec` against `~/.agent-do/manna/staffing.yaml`.
    pub fn resolve(&self, dispatch: &DispatchSpec) -> ResolvedDispatch {
        let actor = dispatch.actor.unwrap_or(DispatchActor::Builder);

        // Operator rows represent human actions (decisions, field checks) and do
        // not fabricate a worker harness unless explicitly specified on the row.
        if actor == DispatchActor::Operator
            && dispatch.runtime.is_none()
            && dispatch.tier.is_none()
            && dispatch.model.is_none()
            && dispatch.level.is_none()
            && dispatch.isolation.is_none()
        {
            return ResolvedDispatch {
                actor,
                runtime: None,
                tier: None,
                model: None,
                model_source: None,
                level: None,
                isolation: None,
                wave_hint: dispatch.wave_hint,
                rationale: dispatch.rationale.clone(),
            };
        }

        let runtime = dispatch.runtime.unwrap_or(self.defaults.runtime);
        let rt_cfg = self.runtimes.get(runtime);
        let level = dispatch.level.unwrap_or(rt_cfg.level);
        let isolation = dispatch.isolation.unwrap_or(rt_cfg.isolation);

        let (tier, model, model_source) = if let Some(explicit_model) = dispatch.model.as_ref() {
            (
                dispatch.tier,
                Some(explicit_model.clone()),
                Some(ModelSource::Explicit),
            )
        } else {
            let effective_tier = dispatch.tier.unwrap_or(rt_cfg.tier);
            match rt_cfg.model_for(effective_tier) {
                Some(configured) => (
                    Some(effective_tier),
                    Some(configured.to_string()),
                    Some(ModelSource::StaffingYaml),
                ),
                None => (Some(effective_tier), None, Some(ModelSource::Unconfigured)),
            }
        };

        ResolvedDispatch {
            actor,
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

    pub fn resolve_optional(&self, dispatch: Option<&DispatchSpec>) -> Option<ResolvedDispatch> {
        dispatch.map(|spec| self.resolve(spec))
    }

    pub fn snapshot_value(&self) -> Value {
        serde_json::to_value(self).unwrap_or(Value::Null)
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
        assert!("cursor".parse::<DispatchRuntime>().is_err());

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
        assert_eq!(resolved.actor, DispatchActor::Builder);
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
        assert_eq!(resolved_explicit.actor, DispatchActor::Reviewer);
        assert_eq!(resolved_explicit.runtime, Some(DispatchRuntime::Antigravity));
        assert_eq!(resolved_explicit.tier, None);
        assert_eq!(
            resolved_explicit.model.as_deref(),
            Some("gemini-custom-preview")
        );
        assert_eq!(resolved_explicit.model_source, Some(ModelSource::Explicit));
        assert_eq!(resolved_explicit.level, Some(DispatchLevel::High));
        assert_eq!(resolved_explicit.isolation, Some(DispatchIsolation::Checkout));

        // Operator ticket without worker fields stays human-only.
        let operator = DispatchSpec {
            actor: Some(DispatchActor::Operator),
            rationale: Some("Erik live feel check".to_string()),
            ..DispatchSpec::default()
        };
        let resolved_op = policy.resolve(&operator);
        assert_eq!(resolved_op.actor, DispatchActor::Operator);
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
