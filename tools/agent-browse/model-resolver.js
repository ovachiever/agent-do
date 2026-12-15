import Anthropic from "@anthropic-ai/sdk";
import { execFileSync, spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const moduleDir = path.dirname(fileURLToPath(import.meta.url));
const localAgentDo = path.resolve(moduleDir, "..", "..", "agent-do");
const cache = new Map();
let anthropicClient = null;

export function clearModelCache() {
	cache.clear();
}

export function resolveModel(role = "vision") {
	if (cache.has(role)) return cache.get(role);
	const executable = process.env.AGENT_DO_BIN || localAgentDo;
	const raw = execFileSync(executable, ["models", "resolve", role, "--json"], {
		encoding: "utf8",
		env: process.env,
	});
	const resolved = JSON.parse(raw);
	if (!resolved.model || !resolved.provider) {
		throw new Error(`agent-browse could not resolve the ${role} model role`);
	}
	cache.set(role, resolved);
	return resolved;
}

function getAnthropicClient() {
	if (!anthropicClient) {
		anthropicClient = new Anthropic({ timeout: 30000, maxRetries: 2 });
	}
	return anthropicClient;
}

function capTokens(candidate, requested) {
	const maxTokens =
		candidate?.capabilities?.max_tokens ?? candidate?.max_tokens;
	if (typeof maxTokens === "number" && maxTokens > 0) {
		return Math.min(requested, maxTokens);
	}
	return requested;
}

function extractPlainText(content) {
	if (typeof content === "string") return content;
	if (!Array.isArray(content)) return String(content || "");
	return content
		.map((item) => {
			if (!item || typeof item !== "object") return "";
			if (
				["text", "input_text", "output_text"].includes(item.type) &&
				item.text
			) {
				return String(item.text);
			}
			return "";
		})
		.filter(Boolean)
		.join("\n");
}

function parseDataUrl(url) {
	if (typeof url !== "string" || !url.startsWith("data:")) return null;
	const match = url.match(
		/^data:([^;,]+)?(?:;charset=[^;,]+)?;base64,([\s\S]+)$/i,
	);
	if (!match) return null;
	return {
		mimeType: match[1] || "image/png",
		data: match[2],
	};
}

function openAIContent(content) {
	if (typeof content === "string") return content;
	if (!Array.isArray(content)) return String(content || "");
	return content
		.map((item) => {
			if (!item || typeof item !== "object") return null;
			if (["text", "input_text", "output_text"].includes(item.type)) {
				return { type: "input_text", text: item.text || "" };
			}
			if (item.type === "image" && item.source?.type === "base64") {
				return {
					type: "input_image",
					image_url: `data:${item.source.media_type || "image/png"};base64,${item.source.data}`,
				};
			}
			if (item.type === "image_url" && item.image_url?.url) {
				return {
					type: "input_image",
					image_url: item.image_url.url,
				};
			}
			if (item.inlineData?.data) {
				return {
					type: "input_image",
					image_url: `data:${item.inlineData.mimeType || "image/png"};base64,${item.inlineData.data}`,
				};
			}
			return null;
		})
		.filter(Boolean);
}

function openRouterContent(content) {
	if (typeof content === "string") return content;
	if (!Array.isArray(content)) return String(content || "");
	return content
		.map((item) => {
			if (!item || typeof item !== "object") return null;
			if (["text", "input_text", "output_text"].includes(item.type)) {
				return { type: "text", text: item.text || "" };
			}
			if (item.type === "image" && item.source?.type === "base64") {
				return {
					type: "image_url",
					image_url: {
						url: `data:${item.source.media_type || "image/png"};base64,${item.source.data}`,
					},
				};
			}
			if (item.type === "image_url" && item.image_url?.url) {
				return {
					type: "image_url",
					image_url: { url: item.image_url.url },
				};
			}
			if (item.inlineData?.data) {
				return {
					type: "image_url",
					image_url: {
						url: `data:${item.inlineData.mimeType || "image/png"};base64,${item.inlineData.data}`,
					},
				};
			}
			return null;
		})
		.filter(Boolean);
}

function googleParts(content) {
	if (typeof content === "string") {
		return [{ text: content }];
	}
	if (!Array.isArray(content)) {
		return [{ text: String(content || "") }];
	}
	const parts = [];
	for (const item of content) {
		if (!item || typeof item !== "object") continue;
		if (
			["text", "input_text", "output_text"].includes(item.type) &&
			typeof item.text === "string"
		) {
			parts.push({ text: item.text });
		} else if (
			item.type === "image" &&
			item.source?.type === "base64" &&
			item.source.data
		) {
			parts.push({
				inlineData: {
					mimeType: item.source.media_type || "image/png",
					data: item.source.data,
				},
			});
		} else if (item.inlineData?.data) {
			parts.push({
				inlineData: {
					mimeType: item.inlineData.mimeType || "image/png",
					data: item.inlineData.data,
				},
			});
		} else if (item.type === "image_url" && item.image_url?.url) {
			const parsed = parseDataUrl(item.image_url.url);
			if (parsed) {
				parts.push({ inlineData: parsed });
			}
		}
	}
	return parts.length > 0 ? parts : [{ text: "" }];
}

async function parseJsonPayload(response) {
	if (
		typeof response.json === "function" &&
		typeof response.text !== "function"
	) {
		return await response.json();
	}
	if (typeof response.text === "function") {
		const raw = await response.text();
		if (!raw) return {};
		try {
			return JSON.parse(raw);
		} catch {
			return { error: { message: raw.slice(0, 500) } };
		}
	}
	return await response.json();
}

async function fetchWithRetry(url, options) {
	let lastError;
	for (let attempt = 0; attempt < 3; attempt += 1) {
		try {
			const response = await fetch(url, {
				...options,
				signal: AbortSignal.timeout(30000),
			});
			if (
				![429, 500, 502, 503, 504].includes(response.status) ||
				attempt === 2
			) {
				return response;
			}
			if (typeof response.text === "function") {
				await response.text();
			}
			lastError = new Error(`Transient HTTP ${response.status}`);
		} catch (error) {
			lastError = error;
			if (attempt === 2) throw error;
		}
		await new Promise((resolve) => setTimeout(resolve, 250 * (attempt + 1)));
	}
	throw lastError;
}

async function callGoogle(candidate, request) {
	if (!process.env.GOOGLE_API_KEY) {
		throw new Error("GOOGLE_API_KEY is unavailable");
	}
	const generation =
		candidate.generation_params || candidate.capabilities?.generation || {};
	const systemParts = [];
	if (request.system) {
		systemParts.push(extractPlainText(request.system));
	}
	const contents = [];
	for (const item of request.messages || []) {
		if (item.role === "system") {
			const sysText = extractPlainText(item.content);
			if (sysText) systemParts.push(sysText);
			continue;
		}
		contents.push({
			role:
				item.role === "assistant" || item.role === "model" ? "model" : "user",
			parts: googleParts(item.content),
		});
	}
	const generationConfig = {
		maxOutputTokens: capTokens(candidate, request.max_tokens || 1024),
		...generation,
	};
	if (request.responseJsonSchema) {
		generationConfig.responseMimeType = "application/json";
		generationConfig.responseJsonSchema = request.responseJsonSchema;
	} else if (request.responseSchema || request.json_schema) {
		generationConfig.responseMimeType = "application/json";
		generationConfig.responseSchema =
			request.responseSchema || request.json_schema;
	} else if (request.responseMimeType) {
		generationConfig.responseMimeType = request.responseMimeType;
	}
	const body = {
		contents,
		generationConfig,
	};
	if (systemParts.length > 0) {
		body.systemInstruction = {
			parts: [{ text: systemParts.filter(Boolean).join("\n\n") }],
		};
	}
	const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(candidate.model)}:generateContent`;
	const response = await fetchWithRetry(endpoint, {
		method: "POST",
		headers: {
			"x-goog-api-key": process.env.GOOGLE_API_KEY,
			"Content-Type": "application/json",
		},
		body: JSON.stringify(body),
	});
	const payload = await parseJsonPayload(response);
	if (!response.ok) {
		const error = new Error(
			payload?.error?.message || `Google HTTP ${response.status}`,
		);
		error.status = response.status;
		throw error;
	}
	const parts = payload?.candidates?.[0]?.content?.parts || [];
	const text = parts
		.filter((part) => part && typeof part.text === "string" && !part.thought)
		.map((part) => part.text)
		.join("\n");
	return { text, provider: "google", model: candidate.model, raw: payload };
}

async function callOpenRouter(candidate, request) {
	if (!process.env.OPENROUTER_API_KEY) {
		throw new Error("OPENROUTER_API_KEY is unavailable");
	}
	const generation =
		candidate.generation_params || candidate.capabilities?.generation || {};
	const messages = [];
	if (request.system) {
		messages.push({
			role: "system",
			content: extractPlainText(request.system),
		});
	}
	for (const item of request.messages || []) {
		messages.push({
			role: item.role || "user",
			content: openRouterContent(item.content),
		});
	}
	const body = {
		model: candidate.model,
		messages,
		max_tokens: capTokens(candidate, request.max_tokens || 1024),
		...generation,
	};
	const schema = request.responseSchema || request.json_schema;
	if (schema) {
		body.response_format = {
			type: "json_schema",
			json_schema: {
				name: "agent_do_response",
				strict: true,
				schema,
			},
		};
	}
	const response = await fetchWithRetry(
		"https://openrouter.ai/api/v1/chat/completions",
		{
			method: "POST",
			headers: {
				Authorization: `Bearer ${process.env.OPENROUTER_API_KEY}`,
				"Content-Type": "application/json",
				"User-Agent": "agent-do/1.0",
			},
			body: JSON.stringify(body),
		},
	);
	const payload = await parseJsonPayload(response);
	if (!response.ok) {
		const error = new Error(
			payload?.error?.message || `OpenRouter HTTP ${response.status}`,
		);
		error.status = response.status;
		throw error;
	}
	const msgContent = payload?.choices?.[0]?.message?.content;
	const text =
		typeof msgContent === "string" ? msgContent : extractPlainText(msgContent);
	return { text, provider: "openrouter", model: candidate.model, raw: payload };
}

async function callOpenAI(candidate, request) {
	if (!process.env.OPENAI_API_KEY) {
		throw new Error("OPENAI_API_KEY is unavailable");
	}
	const generation =
		candidate.generation_params || candidate.capabilities?.generation || {};
	const input = [];
	if (request.system) {
		input.push({
			role: "developer",
			content: extractPlainText(request.system),
		});
	}
	for (const item of request.messages || []) {
		input.push({
			role: item.role === "system" ? "developer" : item.role,
			content: openAIContent(item.content),
		});
	}
	const body = {
		model: candidate.model,
		input,
		max_output_tokens: capTokens(candidate, request.max_tokens || 1024),
		store: false,
		...generation,
	};
	const response = await fetchWithRetry("https://api.openai.com/v1/responses", {
		method: "POST",
		headers: {
			Authorization: `Bearer ${process.env.OPENAI_API_KEY}`,
			"Content-Type": "application/json",
		},
		body: JSON.stringify(body),
	});
	const payload = await parseJsonPayload(response);
	if (!response.ok) {
		const error = new Error(
			payload?.error?.message || `OpenAI HTTP ${response.status}`,
		);
		error.status = response.status;
		throw error;
	}
	const text = (payload.output || [])
		.flatMap((item) => item.content || [])
		.filter((item) => item.type === "output_text")
		.map((item) => item.text || "")
		.join("\n");
	return { text, provider: "openai", model: candidate.model, raw: payload };
}

async function callAnthropic(candidate, request) {
	if (!process.env.ANTHROPIC_API_KEY) {
		throw new Error("ANTHROPIC_API_KEY is unavailable");
	}
	const generation =
		candidate.generation_params || candidate.capabilities?.generation || {};
	const response = await getAnthropicClient().messages.create({
		model: candidate.model,
		max_tokens: capTokens(candidate, request.max_tokens || 1024),
		system: request.system,
		messages: request.messages || [],
		...generation,
	});
	const text = (response.content || [])
		.filter((item) => item.type === "text")
		.map((item) => item.text || "")
		.join("\n");
	return { text, provider: "anthropic", model: candidate.model, raw: response };
}

function isModelNotFound(error) {
	return (error?.status ?? error?.statusCode) === 404;
}

function reportFallback(role, failed, selected) {
	process.stderr.write(
		`agent-do models: ${failed.provider}/${failed.model} was not found; ` +
			`falling back to ${selected.provider}/${selected.model}\n`,
	);
	const code = [
		"import sys",
		"from pathlib import Path",
		'sys.path.insert(0, str(Path(sys.argv[1]) / "lib"))',
		"from telemetry import append_event",
		'append_event("model_fallback", "models", role=sys.argv[2], failed_provider=sys.argv[3], failed_model=sys.argv[4], selected_provider=sys.argv[5], selected_model=sys.argv[6])',
	].join(";");
	spawnSync(
		"python3",
		[
			"-c",
			code,
			path.resolve(moduleDir, "..", ".."),
			role,
			failed.provider,
			failed.model,
			selected.provider,
			selected.model,
		],
		{ stdio: "ignore", env: process.env },
	);
}

export async function callModel(role, request) {
	const resolved = resolveModel(role);
	const candidates = (resolved.candidates || [resolved]).filter(
		(candidate) =>
			(candidate.provider === "google" && process.env.GOOGLE_API_KEY) ||
			(candidate.provider === "anthropic" && process.env.ANTHROPIC_API_KEY) ||
			(candidate.provider === "openrouter" && process.env.OPENROUTER_API_KEY) ||
			(candidate.provider === "openai" && process.env.OPENAI_API_KEY),
	);
	if (!candidates.length) {
		throw new Error(
			`No configured provider credential can serve model role '${role}'`,
		);
	}
	let failed = null;
	let lastError = null;
	for (const candidate of candidates) {
		if (failed) {
			reportFallback(role, failed, candidate);
			failed = null;
		}
		try {
			if (candidate.provider === "google")
				return await callGoogle(candidate, request);
			if (candidate.provider === "anthropic")
				return await callAnthropic(candidate, request);
			if (candidate.provider === "openrouter")
				return await callOpenRouter(candidate, request);
			if (candidate.provider === "openai")
				return await callOpenAI(candidate, request);
			throw new Error(`Unsupported model provider: ${candidate.provider}`);
		} catch (error) {
			if (!isModelNotFound(error)) throw error;
			failed = candidate;
			lastError = error;
		}
	}
	throw new Error(`Model chain exhausted for role '${role}'`, {
		cause: lastError,
	});
}
