// The selection a page opens on: its query when it names valid choices, else the defaults.
// Pure, so the static HTML and the client agree.
import { CPU_ROUTING_GIB, decisionModelOn, runsOn } from "./router.js";
import { hardwareState } from "./hardware.js";

const valid = (map, id) => (id && Object.hasOwn(map, id) ? id : null);

function bySlug(map, slug) {
  if (!slug) return null;
  return Object.values(map).find((m) => m.slug === slug || m.id === slug)?.id || null;
}

function firstVerifiedHardware(hardware, dm) {
  const platforms = Object.entries(dm?.platforms || {}).filter(([, s]) => s === "verified").map(([p]) => p);
  for (const p of platforms) {
    const validated = dm.serving?.[p]?.validatedOn?.find((h) => hardware[h]);
    if (validated) return validated;
    const any = Object.values(hardware).find((h) => h.platform === p);
    if (any) return any.id;
  }
  return null;
}

// Where a decision model is best shown first: the CPU for a small CPU-verified model, else a GPU
// it's verified and runs on, its validated hardware first, else any hardware it runs on.
function preferredHardware(data, dm) {
  const small = dm && (dm.memoryGib || 0) <= CPU_ROUTING_GIB;
  if (data.hardware.cpu && small && dm.platforms?.cpu === "verified" && runsOn(dm, data.hardware.cpu)) return "cpu";
  for (const platform of Object.keys(dm?.platforms || {}).filter((p) => p !== "cpu")) {
    if (dm.platforms[platform] !== "verified") continue;
    const validated = dm.serving?.[platform]?.validatedOn?.find((h) => data.hardware[h] && runsOn(dm, data.hardware[h]));
    if (validated) return validated;
    const any = Object.values(data.hardware).find((h) => h.platform === platform && runsOn(dm, h));
    if (any) return any.id;
  }
  const all = Object.values(data.hardware);
  return ([data.hardware.cpu, ...all].find((h) => h && runsOn(dm, h)) || all[0])?.id;
}

// A style's old id names the style it became.
function renamedStyle(packs, id) {
  return id ? Object.values(packs).find((p) => (p.aliases || []).includes(id))?.id || null : null;
}

// Router mode: connect-x's query keys, then the recipe's defaults, never a model that doesn't run on
// the hardware: another replaces it, and says so (switchedFrom). A style's old id opens the style it
// became, and says so (styleRenamedFrom).
export function routerSelection(data, query = {}) {
  const { recipe } = data;
  const renamed = valid(data.packs, query.style) ? null : renamedStyle(data.packs, query.style);
  const p = valid(data.packs, query.style) || renamed || valid(data.packs, recipe.defaultPack) || recipe.packs[0];
  const asked = bySlug(data.decisionModels, query.decision_model);
  const hw = valid(data.hardware, query.hardware)
    || preferredHardware(data, data.decisionModels[asked || recipe.defaultDecisionModel]);
  const harness = valid(data.harnesses, query.harness) || recipe.harnesses[0];
  const target = query.target === "kubernetes" ? "kubernetes" : "docker";
  return { pack: p, hw, ...decisionModelOn(data, asked, hw), harness, target, ...(renamed ? { styleRenamedFrom: query.style } : {}) };
}

// Engine mode: the link's hardware unless the model doesn't run there, else where it's verified.
export function engineSelection(data, query = {}) {
  const asked = valid(data.hardware, query.hardware);
  const runs = asked && hardwareState(data.dm, data.hardware[asked], data.hardware).state !== "unsupported";
  const hw = (runs ? asked : null) || firstVerifiedHardware(data.hardware, data.dm) || Object.keys(data.hardware)[0];
  const judgment = valid(data.judgments, query.judgment) || Object.keys(data.judgments)[0] || null;
  const target = query.target === "kubernetes" ? "kubernetes" : "docker";
  const replicas = Math.min(Math.max(parseInt(query.replicas, 10) || 1, 1), 8);
  const lang = ["curl", "python", "typescript"].includes(query.lang) ? query.lang : "curl";
  return { hw, judgment, target, replicas, lang };
}

export function readQuery(keys) {
  const sp = new URLSearchParams(window.location.search);
  return Object.fromEntries(keys.map((k) => [k, sp.get(k)]));
}
