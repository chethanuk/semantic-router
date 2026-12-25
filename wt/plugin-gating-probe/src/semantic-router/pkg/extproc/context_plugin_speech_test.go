package extproc

import (
	"fmt"
	"testing"

	ext_proc "github.com/envoyproxy/go-control-plane/envoy/service/ext_proc/v3"
	"github.com/stretchr/testify/require"

	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/classification"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/config"
)

const contextSpeechConfigYAML = `
version: v0.5
recipes:
  - name: default
    signals:
      keywords:
        - name: refund_request
          operator: OR
          keywords: ["refunds"]
    decisions:
      - name: refund_voice
        rules:
          operator: AND
          conditions:
            - type: keyword
              name: refund_request
        modelRefs:
          - model: voice-model
            use_reasoning: false
%s
providers:
  defaults:
    model: voice-model
  models:
    - name: voice-model
      provider_model_id: voice-upstream
      api_format: speech
      backend_refs:
        - endpoint: 127.0.0.1:8001
          provider: vllm-omni
global:
  stores:
    vector_store: {enabled: true, backend_type: memory}
`

const contextSpeechPluginYAML = `
        plugins:
          - type: context
            configuration:
              enabled: true
              sources:
                - type: rag
                  backend: vectorstore
                  backend_config:
                    vector_store_id: %s
                  match:
                    recall: {method: embedding, top_k: 1, min_similarity: %s}
`

// A speech backend speaks the input text and has nowhere to put retrieved
// context, so a decision's context plugin must not stop the request from
// reaching it.
func TestSpeechRequestReachesBackendWhenDecisionRetrievesContext(t *testing.T) {
	for _, tt := range []struct {
		name          string
		plugin        bool
		minSimilarity string
	}{
		{name: "no context plugin"},
		{name: "context plugin finds nothing", plugin: true, minSimilarity: "0.999"},
		{name: "context plugin finds a document", plugin: true, minSimilarity: "0.3"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			fixture, storeID := contextRouter(t)
			plugin := ""
			if tt.plugin {
				plugin = fmt.Sprintf(contextSpeechPluginYAML, storeID, tt.minSimilarity)
			}
			cfg, err := config.ParseYAMLBytes([]byte(fmt.Sprintf(contextSpeechConfigYAML, plugin)))
			require.NoError(t, err)
			classifiers, err := classification.BuildRecipeClassifiers(cfg)
			require.NoError(t, err)
			router := &OpenAIRouter{
				Config:             cfg,
				Classifier:         classifiers.Default(),
				RecipeClassifiers:  classifiers,
				Cache:              &spyCache{},
				CredentialResolver: newTestCredentialResolver(cfg),
				RuntimeRegistry:    fixture.RuntimeRegistry,
			}

			ctx := &RequestContext{Headers: map[string]string{}, TraceContext: t.Context()}
			_, err = router.handleRequestHeaders(newRequestHeaders("POST", "/v1/audio/speech"), ctx)
			require.NoError(t, err)
			response, err := router.handleRequestBody(&ext_proc.ProcessingRequest_RequestBody{
				RequestBody: &ext_proc.HttpBody{
					Body:        []byte(`{"model":"` + config.DefaultEntrypointModel + `","input":"` + contextQuery + `","voice":"alloy"}`),
					EndOfStream: true,
				},
			}, ctx)
			require.NoError(t, err)
			require.Equal(t, "refund_voice", ctx.VSRSelectedDecisionName)
			require.Nil(t, response.GetImmediateResponse(), "the client got an error instead of speech: %s", response.GetImmediateResponse().GetBody())
			require.JSONEq(t, `{"model":"voice-upstream","input":"`+contextQuery+`","voice":"alloy"}`,
				string(response.GetRequestBody().GetResponse().GetBodyMutation().GetBody()))
		})
	}
}
