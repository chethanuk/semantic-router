# Private Assistant Model Card

## Overview

Open Weights recommends vLLM models for every level. The private and private-hard routes start on general.
Session titles and compactions can match earlier routes. A later turn the Router reads as non-private can
carry earlier conversation to a hosted endpoint.

## Model details

- **Entrypoint:** `vllm-sr/private-assistant`, also served as `vllm-sr/auto` when it is the configuration's only recipe.
- **Version:** 1.0.0.
- **Levels:** free, fast and general take everyday and private work; strong and max take hard work. The Open Weights
  recommendation style, the default, suggests open models for every level; the Hybrid AI style keeps the lower levels
  local and puts strong and max in the cloud. Any model can take a level's place.
- **Decision model:** one System One call reads each user instruction (role, complexity, relation to the session,
  feedback on the last answer, pace, and whether it carries private data); `vllm-sr/vela3.1-fast` by default on a
  CPU and `vllm-sr/d3-flash` on a GPU, and any decision model that runs there can take its place.
- **License:** Apache-2.0.

## Intended use

People who run their own AI, and companies that keep data on their own servers, with an agent harness or a chat
client. One configuration serves every agent harness the Router reads, such as Claude Code, Codex, OpenCode, OpenClaw
and Antigravity.

## Routing behavior

The first matching route wins. Only a user's instruction gets a decision: a tool loop keeps the instruction's model,
and a subagent is decided on its own task. Titles and compactions take precedence over the private routes. Both private
routes take precedence over effort moves.

| Route | When | Where it goes |
| --- | --- | --- |
| `titles` | a harness's side call, such as a session title, at most 12K tokens, no picture | the free level, a fast model behind it |
| `housekeeping` | a compaction | the fast level, low effort |
| `private-hard` | private data or a confidentiality cue, hard | the general level, high effort |
| `private` | private data or a confidentiality cue, or no reading at all | the general level, low effort |
| `escalate` | the user says the last answer was wrong | one step up the ladder |
| `faster` | the user asks for a faster answer | one step down the ladder |
| `another-approach` | the user wants another approach | the next model on the ladder |
| `deeper` | the user asks for more careful reasoning | one step up the ladder |
| `keep-satisfied` | the message opens by approving the last answer or asking to go on | the same model and effort |
| `escalate-reask` | the instruction asks the same again | one step up the ladder |
| `keep-clarify` | anything but work, the user asks for a clarification | the same model and effort |
| `keep` | the instruction goes on with the same task, the same kind of work as the last instruction | the same model and effort |
| `plan-hard` | a plan, hard | the strong level, high effort |
| `plan` | a plan | the general level, high effort |
| `review-hard` | a review, hard | the strong level, high effort |
| `review` | a review | the general level, high effort |
| `implement-hard` | work, hard | the strong level, low effort |
| `pictures-free` | a question, easy, at most 12K tokens, with a picture | the free level, a fast model behind it |
| `pictures` | with a picture | the style's vision models |
| `quick-free` | a question, easy, at most 12K tokens, no picture | the free level, a fast model behind it |
| `quick-medium` | a question, medium or hard | the general level, low effort |
| `quick` | a question | the fast level, low effort |
| `implement` | anything else | the general level, low effort |

The ladder, cheapest step first. A slot names a level's model in the style: `strong` is the strong level's first
choice, `strong.1` its second model.

| Step | Slot | Effort |
| --- | --- | --- |
| 1 | `free` | the model's own |
| 2 | `fast` | the model's own |
| 3 | `general` | low |
| 4 | `general` | high |
| 5 | `strong` | low |
| 6 | `strong` | high |
| 7 | `max` | high |

A wrong answer, a re-ask or "think harder" moves one step up this ladder; on the general and
strong levels the effort rises from low to high before the level changes.

Examples:

- Plan: "Plan how to back up the family photo library to two places, with a restore test."
- Implement: "Write a script that renames my scanned receipts by date."
- Private: "Summarize this lease for Jane Doe, 12 Oak Street, and list what she owes each month."
- Hard: "Find the race in this lock-free queue and prove the fix is linearizable."

## Requirements

- Models for its levels, from any provider or endpoint. The Open Weights style, the default, recommends open models
  served by vLLM for every level. The Hybrid AI style recommends them on your own machine for the free, fast and general
  levels (Gemma 4 E4B, Gemma 4 26B A4B, Qwen3.8 27B), and Claude or GPT for the strong and max levels.
- A decision model to read the instructions; `decision_model.default` in `recipe.yaml` names the one for a CPU and
  the one for a GPU.

## Data handling and safety

The decision model runs inside the Router and reads each instruction once. Requests that match the private or
private-hard route start on general. Session titles and compactions can match earlier routes, which use the free-tier pool
and fast level respectively. Compactions can carry earlier conversation. Closed Models recommends hosted models for
general. A hosted binding sends requests to its provider.

A continuation can match a private route when the current instruction has a privacy signal or confidentiality cue.
A later turn the Router reads as non-private can carry the earlier conversation to a higher level, even on the same subject.
Routing memory keeps labels, counts and hashes of a session, never what anyone wrote, and expires when the session goes idle.

## Quick start

```bash
vllm-sr serve --recipe private-assistant
```

The Dashboard opens on the recipe's setup: connect your models, local or from a cloud provider, keep or replace
the recommended ones for each level, test them and activate. Then connect your agent, for example
`vllm-sr connect claude-code --check`.

## Evaluation

`probes.yaml` holds one probe for each route. CI composes the recipe with its default style and runs them on CPU with d3-mini, the decision model they're written against, and validates the configuration of every supported style. They check the recipe's rules; another decision model, a default included, may read some of them differently.

## Limitations

- Privacy is read per instruction, with the instruction and answer before it. A hard, non-private instruction later in
  a session that handled private data earlier climbs to the strong level with the conversation it carries. For strict
  containment, keep local models on every level, as the default style does.
- The decision model's readings choose the route; a smaller decision model reads them less reliably.
- Quality, cost and data handling follow the models you bind.

## References

- [Connect an agent harness](https://vllm-sr.ai/docs/installation/agent-harness)
- [Session identification](https://vllm-sr.ai/docs/api/session-identification)
- [System One](https://vllm-sr.ai/docs/system-one/overview)
