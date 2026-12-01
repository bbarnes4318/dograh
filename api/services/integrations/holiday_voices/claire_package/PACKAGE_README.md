# Claire browser demo provisioning package

This is a preparation package, not a deployed agent. The source retains the supplied 10-node / 38-edge workflow and adapts phone-only behavior for a private browser demo. `Claire_Demo_Tool_Bindings.json` defines the proposed least-privilege node assignments. `bind_claire.py` fills the actual IDs returned by Dograh's existing Holiday Voices installer. The demo workflow deliberately excludes `transfer_to_team`; the source keeps reporting disabled until bound.

## Provisioning sequence (coding agent)

1. Inspect the running Dograh version and the existing Holiday Voices installer in `api/services/integrations/holiday_voices/`. Compare `main` and the deployed branch. Establish a dedicated demo-only organization and verify its provider ID. Do not repoint tools shared with a real store or insurance workflows.
2. Establish the server-side demo-only commerce credential/gateway and bind each browser voice run to the current verified private sandbox. Validate the actual `hv_session_id` / `hv_session_token` presets before allowing any tools. No browser-selected tenant, no real transfers, payments or communications. The existing production-store engine credential is not a substitute. Verify the `send_checkout_link` route records only sandbox messages. Do not run the installer against live credentials for this demo.
3. Inside the appropriate Dograh API environment, use the existing installer (environment variables below must be securely provided by the operator; never paste secrets into prompts or shell history):

```bash
python -m api.services.integrations.holiday_voices.cli \
  --provider-id "$DEMO_PROVIDER_ID" \
  --base-url "$DEMO_API_BASE_URL" \
  --tools-only > claire-tool-install-result.json
```

`HV_ENGINE_KEY` must be provided securely or an existing verified demo-only credential reused. This installer creates/updates 20 HTTP tools plus transfer and end-call tools; do not expose the transfer tool to public Claire. Verify the result and actual organization inventory, IDs, URLs, credential scope, and schema. The installer upserts by name/category, so use a dedicated demo organization. If the deployed CLI lacks `--tools-only`, bring the existing implementation forward in a scoped change; do not duplicate it.

4. Only AFTER verifying server-side sandbox context initialization and reporting credential scope, run:

```bash
python bind_claire.py \
  --install-result claire-tool-install-result.json \
  --expected-org-id "$DEMO_ORG_ID" \
  --demo-api-base-url "$DEMO_API_BASE_URL" \
  --confirm-demo-only-context \
  --output Holiday_Voices_Claire_Demo_Configured.json
```

The confirmation flag is an operator assertion, not a security check. The utility does not verify a running service, provision sandbox credentials or call Dograh. It validates UUIDs and organization ID and prepares an import draft. The normal phone pre-call fetch stays disabled; the verified server-side browser integration must supply both required context presets before the run starts. The actual provider, speech, model and embed settings must be configured in Dograh separately. Review imported draft against the current schema, test every enabled tool against isolated sandbox records, and verify reporting. Do not publish until approved.

5. Use Dograh's existing Embed feature (inline/headless), verify voice plus real sandbox actions, budget limits and cross-sandbox isolation, then present the rendered demo for approval. Never make real calls or send real messages during QA.
