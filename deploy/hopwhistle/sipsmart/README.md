# SIPSmart outbound for Dograh (ARI)

Dograh originates calls in Asterisk, not Hoppwhistle FreeSWITCH. The carrier selector now accepts SIPSmart for an individual ARI configuration. Existing FracTEL, Mash, caller routing, inbound routes and transfer settings remain unchanged. No database migration is needed. No automatic fallback is introduced: a failed SIPSmart call is handled by the existing call failure path. This avoids duplicate originates after an ambiguous result.

## Stage and verify before activation

1. Inspect the live Asterisk mounts and current endpoint definitions (read-only):
   ```sh
   docker inspect --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}' dograh-asterisk
   docker exec dograh-asterisk asterisk -rx 'pjsip show endpoints'
   docker exec dograh-asterisk asterisk -rx 'core show channels count'
   ```
2. Confirm with SIPSmart that the actual Asterisk public egress IP is authorized for termination, the account accepts E.164 with no tech prefix, which DIDs may be presented, and who signs STIR/SHAKEN. The existing Hoppwhistle SIPSmart gateway is IP-authenticated on sip.sipsmart.io:5060, no registration, PCMU/PCMA, no OPTIONS polling. Dograh's existing local signing is FracTEL-specific; do not assume SIPSmart calls receive the same attestation.
3. Stage the supplied outbound-only PJSIP endpoint and reject-inbound dialplan in the persistent Asterisk config, after checking for existing sections named sipsmart or sipsmart-no-inbound (including included files). Back up the actual mounted files. Do not overwrite any existing endpoint, transport, NAT, firewall, DID or inbound config. Verify the existing transport can reach SIPSmart; if needed have the operator select the appropriate existing UDP transport. No registration/auth credentials are required for IP authentication.
4. When campaigns are paused and Asterisk has zero active channels, reload only the PJSIP module and dialplan, verify the endpoint is loaded (`pjsip show endpoint sipsmart`, `pjsip show aor sipsmart`). A loaded endpoint is not proof of successful termination. Restore backups if load fails. Do not restart Asterisk or flush Redis.
5. Build and test the Dograh revision using the repository's existing local CI and staging procedure. Check that no legacy bind mount shadows the native provider or dialing module. Preserve the production UI guard and existing deployment overrides. Update API/worker services only using the approved quiet-window deployment. Do not change global trunk or transfer settings.
6. In AI Voice > Telephony, configure SIPSmart for one dedicated ARI configuration. Ensure its caller-ID pool contains only DIDs the carrier authorizes for this account; retain existing default configuration and other campaign assignments. A caller ID explicitly mapped to a different trunk is rejected. The SIPSmart selection accepts US NANP numbers only and normalizes destination and caller ID to +1XXXXXXXXXX. No raw SIP dial strings are accepted on this selection. Do not change the inbound callback route.
7. Assign one test campaign to that configuration, using one authorized caller ID and a consenting internal test recipient. Keep concurrency at one. Confirm the actual ARI endpoint is PJSIP/+1...@sipsmart, SIP response/answer, two-way audio, displayed caller ID, hangup, transfer (unchanged path), recording, and completed workflow/CDR. Verify carrier CDR and attestation. Confirm DNC/consent and other existing outbound compliance checks remain active; carrier selection does not grant permission to dial. Only then expand gradually.

## Rollback

Pause the test campaign and restore its previous telephony configuration (or previous outbound carrier). No global changes are required. Wait for zero active channels before restoring the Asterisk config backups and reloading, if the endpoint must be removed. Do not delete numbers or change existing routes. If the app must be rolled back, restore the previous image only after no configuration still references sipsmart.
