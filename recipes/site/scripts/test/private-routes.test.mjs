import test from "node:test";
import assert from "node:assert/strict";
import { routerData } from "../../src/lib/builder-data.js";
import { routerSteps } from "../../src/lib/router.js";

const DECISIONS = ["private", "private-hard"];

// The shape routerData() hands the page: each style's composed setup() and its pack's providers.
function page(styles) {
  return {
    recipe: { id: "private-assistant", version: "1.0.0", entrypoint: "vllm-sr/private-assistant", levels: ["general"], harnesses: [] },
    packs: Object.fromEntries(Object.entries(styles).map(([id, s]) => [id, {
      id,
      title: id,
      levels: { general: ["wrong/pack-level"] },
      models: Object.fromEntries(Object.entries(s.providers).map(([m, provider]) => [m, { provider }])),
    }])),
    setups: Object.fromEntries(Object.entries(styles).map(([id, s]) => [id, {
      decisions: [...DECISIONS, "quick"].map((name) => ({ name, steps: [{ recommended: (name === "private-hard" && s.hard) || s.order }] })),
    }])),
    decisionModels: {},
    hardware: {},
    harnesses: {},
    levels: [{ id: "general", title: "General" }],
  };
}

const data = page({
  "closed-models": { order: ["a/sonnet", "g/hydrogen"], hard: ["g/hydrogen", "a/sonnet"], providers: { "a/sonnet": "anthropic", "g/hydrogen": "gemini" } },
  "hybrid-ai": { order: ["q/qwen", "g/gemma"], providers: { "q/qwen": "vllm", "g/gemma": "vllm" } },
  "open-weights": { order: ["z/glm", "q/qwen"], providers: { "z/glm": "vllm", "q/qwen": "vllm" } },
  "local-then-hosted": { order: ["q/qwen", "a/sonnet"], providers: { "q/qwen": "vllm", "a/sonnet": "anthropic" } },
  unbound: { order: ["x/unbound", "x/custom"], providers: { "x/custom": "my-gateway" } },
  "no-fallback": { order: ["a/sonnet"], providers: { "a/sonnet": "anthropic" } },
  "openai-repeated": { order: ["o/gpt", "o/gpt"], providers: { "o/gpt": "openai" } },
});

const cases = {
  "closed-models": [["a/sonnet", "anthropic", "hosted"], ["g/hydrogen", "gemini", "hosted"]],
  "hybrid-ai": [["q/qwen", "vllm", "self-run"], ["g/gemma", "vllm", "self-run"]],
  "open-weights": [["z/glm", "vllm", "self-run"], ["q/qwen", "vllm", "self-run"]],
  "local-then-hosted": [["q/qwen", "vllm", "self-run"], ["a/sonnet", "anthropic", "hosted"]],
  unbound: [["x/unbound", null, "unresolved"], ["x/custom", "my-gateway", "unresolved"]],
  "no-fallback": [["a/sonnet", "anthropic", "hosted"]],
  "openai-repeated": [["o/gpt", "openai", "hosted"]],
};

// Where private-hard has its own order, so reading one route for the other fails.
const hardCases = {
  "closed-models": [["g/hydrogen", "gemini", "hosted"], ["a/sonnet", "anthropic", "hosted"]],
};

for (const [pack, expected] of Object.entries(cases)) {
  test(`setup shows where private requests are recommended to go: ${pack}`, () => {
    const steps = routerSteps(data, { pack, dm: "none", hw: "cpu", harness: "none" });
    assert.deepEqual(
      (steps.privateRoutes || []).map((r) => [r.name, r.models.map((m) => [m.id, m.provider, m.destination])]),
      DECISIONS.map((name) => [name, (name === "private-hard" && hardCases[pack]) || expected]),
    );
  });
}

test("the data built for the page keeps the recommended models of the private routes", () => {
  const content = {
    packs: [{ id: "closed-models", models: { "a/sonnet": { provider: "anthropic" } } }],
    setups: { "private-assistant": { "closed-models": { decisions: DECISIONS.map((name) => ({ name, steps: [{ recommended: ["a/sonnet"] }] })) } } },
    judgments: [], decisionModels: [], harnesses: [], taxonomy: {},
  };
  const recipe = { id: "private-assistant", packs: { supported: ["closed-models"] }, decisionModel: {}, decisions: [] };
  const steps = routerSteps({ ...routerData(content, recipe), levels: [] }, { pack: "closed-models", dm: "none", hw: "cpu", harness: "none" });
  assert.deepEqual(steps.privateRoutes.map((r) => r.models.map((m) => m.id)), [["a/sonnet"], ["a/sonnet"]]);
});
