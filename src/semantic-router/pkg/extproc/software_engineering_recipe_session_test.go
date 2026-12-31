package extproc

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os/exec"
	"strings"
	"sync"
	"testing"

	"github.com/stretchr/testify/require"
	"gopkg.in/yaml.v3"

	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/config"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/headers"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/routing"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/sessiontelemetry"
)

// signalAnswers is what the fake System One decision model reads in a turn.
// A question it does not name is a choice the fake cannot answer, which fails
// the test.
type signalAnswers struct {
	complexity, continuity, feedback, pace, role string
	sameKind, roleChange                         float64
}

var (
	readsHardWork   = signalAnswers{complexity: "hard", continuity: "new", feedback: "neutral", pace: "normal", role: "work"}
	readsThatsWrong = signalAnswers{complexity: "hard", continuity: "continues", feedback: "negative-explicit", pace: "normal", role: "work", sameKind: 0.9}
	readsQuickly    = signalAnswers{complexity: "easy", continuity: "continues", feedback: "neutral", pace: "faster", role: "ask", sameKind: 0.9}
)

type fakeDecisionModel struct {
	mu      sync.Mutex
	answers signalAnswers
}

func (f *fakeDecisionModel) set(answers signalAnswers) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.answers = answers
}

func (f *fakeDecisionModel) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method == http.MethodGet {
		_, _ = w.Write([]byte(`{"data":[{"id":"fake-decider","question_types":["choice","noul","score","set"]}]}`))
		return
	}
	var request struct {
		Questions map[string]struct {
			Type     string         `json:"type"`
			Criteria map[string]any `json:"criteria"`
		} `json:"questions"`
	}
	if err := json.NewDecoder(r.Body).Decode(&request); err != nil || len(request.Questions) == 0 {
		http.Error(w, "unexpected request", http.StatusBadRequest)
		return
	}
	f.mu.Lock()
	a := f.answers
	f.mu.Unlock()
	choices := map[string]string{
		"systemone:complexity": a.complexity, "systemone:continuity": a.continuity,
		"systemone:feedback": a.feedback, "systemone:pace": a.pace, "systemone:role": a.role,
	}
	nouls := map[string]float64{"systemone:same-kind": a.sameKind, "systemone:role-change": a.roleChange}
	answers := map[string]any{}
	for id, question := range request.Questions {
		if question.Type == "noul" {
			value, ok := nouls[id]
			if !ok {
				http.Error(w, "unknown question "+id, http.StatusBadRequest)
				return
			}
			answers[id] = map[string]any{"type": "noul", "noul": value, "input_coverage": "complete"}
			continue
		}
		choice := choices[id]
		if _, ok := question.Criteria[choice]; !ok {
			http.Error(w, "unknown question "+id, http.StatusBadRequest)
			return
		}
		probabilities := map[string]float64{}
		for label := range question.Criteria {
			probabilities[label] = 0
		}
		probabilities[choice] = 1
		answers[id] = map[string]any{"type": "choice", "choice": choice, "probabilities": probabilities, "confidence": 1, "input_coverage": "complete"}
	}
	_ = json.NewEncoder(w).Encode(map[string]any{"model": "fake-decider", "answers": answers, "usage": map[string]any{"input_tokens": 1}})
}

// softwareEngineeringHarness serves the shipped Software Engineering recipe on
// the closed models, as recipes/tools/compose.py writes it. Only the addresses
// change: every provider and the decision model point at local fakes. edits
// change the composed document.
func softwareEngineeringHarness(t *testing.T, decider *fakeDecisionModel, edits ...func(map[string]any)) *servedModelHarness {
	t.Helper()
	composed, err := exec.Command("python3", "../../../../recipes/tools/compose.py", "software-engineering", "--style", "closed-models").Output()
	require.NoError(t, err, "compose.py needs python3 with PyYAML")
	var document map[string]any
	require.NoError(t, yaml.Unmarshal(composed, &document))

	sessiontelemetry.ResetRouterSessionMemoryForTesting()
	t.Cleanup(sessiontelemetry.ResetRouterSessionMemoryForTesting)
	backend := &servedModelBackend{}
	upstreams := httptest.NewServer(backend)
	t.Cleanup(upstreams.Close)
	decisions := httptest.NewServer(decider)
	t.Cleanup(decisions.Close)

	for _, model := range document["providers"].(map[string]any)["models"].([]any) {
		for _, ref := range model.(map[string]any)["backend_refs"].([]any) {
			ref := ref.(map[string]any)
			ref["endpoint"] = strings.TrimPrefix(upstreams.URL, "http://")
			ref["protocol"] = "http"
			if auth, ok := ref["auth"].(map[string]any); ok {
				t.Setenv(auth["api_key_env"].(string), "fake-key")
			}
		}
	}
	global := document["global"].(map[string]any)
	t.Setenv("FAKE_DECIDER_KEY", "fake-key")
	global["model_catalog"].(map[string]any)["deployments"] = map[string]any{"primary": map[string]any{
		"provider": "systemone", "schema": "vllm-sr/4.0", "model": "fake-decider", "timeout_ms": 3000,
		"endpoint": decisions.URL + "/v1/systemone", "auth": map[string]any{"api_key_env": "FAKE_DECIDER_KEY"},
	}}
	for _, edit := range edits {
		edit(document)
	}
	encoded, err := yaml.Marshal(document)
	require.NoError(t, err)
	cfg, err := config.ParseYAMLBytes(encoded)
	require.NoError(t, err)

	router := newLooperRouter(t, cfg)
	opts := routing.DefaultOptions
	opts.ExecutesFallback = true
	return &servedModelHarness{router: router, engine: routing.NewEngine(router, opts), set: router.upstreamSet(), backend: backend}
}

// routedTurn is what one turn of a session was routed to.
type routedTurn struct {
	decision, model, upstreamModel, effort, move string
}

// softwareEngineeringTurns runs one agent session through implement-hard,
// escalate, a tool turn and faster, with a second session starting in between,
// and returns what each turn was routed to beside what the recipe promises.
func softwareEngineeringTurns(t *testing.T, edits ...func(map[string]any)) (names []string, got, want []routedTurn) {
	t.Helper()
	decider := &fakeDecisionModel{}
	harness := softwareEngineeringHarness(t, decider, edits...)
	const opus, upstreamOpus = "anthropic/claude-opus-5.5", "claude-opus-5-5"
	toolUse := map[string]any{"role": "assistant", "content": []map[string]any{{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": map[string]any{"command": "go test ./..."}}}}
	toolResult := map[string]any{"role": "user", "content": []map[string]any{{"type": "tool_result", "tool_use_id": "toolu_1", "content": "FAIL: leaked connection"}}}

	sessions := map[string][]map[string]any{}
	for _, turn := range []struct {
		name, session string
		answers       signalAnswers
		add           []map[string]any
		want          routedTurn
	}{
		{"implement-hard", "a", readsHardWork, []map[string]any{agentUserText("Fix the worker so that it closes its connection on timeout.")},
			routedTurn{"implement-hard", opus, upstreamOpus, "low", headers.LadderMoveFresh}},
		{"escalate", "a", readsThatsWrong, []map[string]any{agentAssistantText("Done."), agentUserText("That's wrong: when the timeout fires, the worker leaks its connection. Fix it.")},
			routedTurn{"escalate", opus, upstreamOpus, "high", headers.LadderMoveEffortUp}},
		{"a second session starts on its own", "b", readsHardWork, []map[string]any{agentUserText("Add a cache with a time to live to the config loader.")},
			routedTurn{"implement-hard", opus, upstreamOpus, "low", headers.LadderMoveFresh}},
		{"tool turn", "a", readsThatsWrong, []map[string]any{toolUse, toolResult},
			routedTurn{"escalate", opus, upstreamOpus, "high", headers.LadderMoveHold}},
		{"faster", "a", readsQuickly, []map[string]any{agentAssistantText("Done."), agentUserText("Just the answer, quickly: which file do I change? One line.")},
			routedTurn{"faster", opus, upstreamOpus, "low", headers.LadderMoveEffortDown}},
	} {
		decider.set(turn.answers)
		sessions[turn.session] = append(sessions[turn.session], turn.add...)
		body, err := json.Marshal(map[string]any{
			"model": "vllm-sr/auto", "max_tokens": 2048, "messages": sessions[turn.session],
			"tools": []map[string]any{{"name": "Bash", "input_schema": map[string]any{"type": "object"}}},
		})
		require.NoError(t, err)
		call := harness.send(t, "/v1/messages", string(body), routing.HeaderField{Name: "x-claude-code-session-id", Value: turn.session})
		require.Equal(t, http.StatusOK, call.status, "%s: %s", turn.name, call.body)
		require.NotContains(t, call.header.Get(headers.VSRWarnings), "signal_failed", turn.name)
		require.Len(t, call.bodies, 1, turn.name)

		names = append(names, turn.name)
		want = append(want, turn.want)
		got = append(got, routedTurn{
			decision:      call.header.Get(headers.VSRSelectedDecision),
			model:         call.header.Get(headers.VSRSelectedModel),
			upstreamModel: call.called[0],
			effort:        sentEffort(t, call),
			move:          call.header.Get(headers.VSRLadderMove),
		})
	}
	return names, got, want
}

// The shipped Software Engineering recipe keeps its promise across a session:
// hard work starts on Opus at low effort, "that's wrong" raises the effort, a
// tool turn holds it, "quickly" lowers it, and another session is unaffected.
func TestSoftwareEngineeringRecipeAcrossASession(t *testing.T) {
	names, got, want := softwareEngineeringTurns(t)
	for i, name := range names {
		require.Equal(t, want[i], got[i], "routing first diverges at turn %d, %q", i+1, name)
	}
}

// The check above reads the step, not only the decision: without the recipe's
// high-effort Opus step, "that's wrong" still matches escalate but no longer
// reaches Opus at high effort.
func TestSoftwareEngineeringSessionCheckCatchesALostLadderStep(t *testing.T) {
	_, got, want := softwareEngineeringTurns(t, func(document map[string]any) {
		recipe := document["recipes"].([]any)[0].(map[string]any)
		for _, entry := range recipe["decisions"].([]any) {
			decision := entry.(map[string]any)
			if decision["name"] != "escalate" {
				continue
			}
			refs := decision["modelRefs"].([]any)
			kept := refs[:0]
			for _, ref := range refs {
				if step := ref.(map[string]any); step["model"] != "anthropic/claude-opus-5.5" || step["reasoning_effort"] != "high" {
					kept = append(kept, ref)
				}
			}
			require.Len(t, kept, len(refs)-1)
			decision["modelRefs"] = kept
		}
	})
	require.Equal(t, "escalate", got[1].decision)
	require.NotEqual(t, want[1], got[1])
}
