-- Executed only by deploy/music/provision.py. No customer integrations, DNC,
-- user settings, webhooks, workflows, phone-number rows or business credentials
-- are cloned. Source IDs and the exact approved configuration fingerprints
-- come from live discovery. A dry run is a genuinely read-only transaction.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';
\if :apply
  SELECT pg_advisory_xact_lock(hashtext('hoppwhistle-music-provision-v1'));
  -- Carrier-side reservation and the operator allocation window prevent
  -- competing assignments. Do not lock a shared production table.
\else
  SET TRANSACTION READ ONLY;
\endif

\echo 'Checking the approved live source organization, AI model configuration and ARI account'
SELECT id AS source_org FROM organizations
WHERE provider_id = :'source_provider' AND provider_id <> 'org_hoppwhistle-music' \gset
SELECT id AS source_model FROM organization_configurations
WHERE organization_id = :source_org AND key = 'MODEL_CONFIGURATION_V2'
AND encode(sha256(convert_to(value::jsonb::text,'UTF8')), 'hex') = :'model_sha' \gset
SELECT id AS source_ari FROM telephony_configurations
WHERE organization_id = :source_org AND id = :ari_id AND provider = 'ari'
AND encode(sha256(convert_to(credentials::jsonb::text,'UTF8')), 'hex') = :'ari_sha'
AND coalesce(credentials->>'ari_endpoint','') <> ''
AND coalesce(credentials->>'app_name','') <> ''
AND coalesce(credentials->>'app_password','') <> ''
AND lower(coalesce(credentials->>'outbound_carrier','')) = 'sipsmart'
\gset

SELECT coalesce((SELECT id FROM organizations WHERE provider_id='org_hoppwhistle-music'),0) AS music_org,
       coalesce((SELECT id FROM users WHERE provider_id='hoppwhistle-music'),0) AS music_user
\gset
SELECT (:music_org = 0 AND :music_user = 0) AS fresh, 0 AS music_config \gset

\echo 'Checking caller ID and dedicated identity; no takeover, no legacy pool copy'
SELECT 1 / ((:'did' ~ '^\+1[2-9][0-9]{9}$')::int);
SELECT 1 / ((NOT EXISTS (
  SELECT 1 FROM telephony_phone_numbers
  WHERE organization_id <> :music_org
    AND right(regexp_replace(address_normalized,'[^0-9]','','g'),10) = right(:'did',10)
))::int);
SELECT 1 / ((NOT EXISTS (
  SELECT 1 FROM telephony_configurations c
  CROSS JOIN LATERAL jsonb_array_elements_text(
    CASE WHEN jsonb_typeof(c.credentials::jsonb->'from_numbers')='array'
    THEN c.credentials::jsonb->'from_numbers' ELSE '[]'::jsonb END ||
    CASE WHEN jsonb_typeof(c.credentials::jsonb->'pool_numbers')='array'
    THEN c.credentials::jsonb->'pool_numbers' ELSE '[]'::jsonb END
  ) n(number)
  WHERE c.organization_id <> :music_org
    AND right(regexp_replace(n.number,'[^0-9]','','g'),10) = right(:'did',10)
))::int);

\if :fresh
  SELECT 1 / ((NOT EXISTS (SELECT 1 FROM users WHERE lower(email)='voice@music.netenroll.com'))::int);
\else
  SELECT 1 / ((EXISTS (
      SELECT 1 FROM users u JOIN organization_users m ON m.user_id=u.id
      WHERE u.id=:music_user AND m.organization_id=:music_org
      AND u.selected_organization_id=:music_org AND u.is_superuser IS FALSE
      AND u.password_hash IS NULL AND u.email='voice@music.netenroll.com'
    ) AND (SELECT count(*) FROM organization_users WHERE user_id=:music_user)=1
      AND (SELECT count(*) FROM organization_users WHERE organization_id=:music_org)=1
  )::int);
  -- An existing account is not overwritten. Any drift or differently authorized
  -- credentials requires an explicit operator change rather than a destructive rerun.
  SELECT id AS music_config FROM telephony_configurations
  WHERE organization_id=:music_org AND name='Music approved SIPSmart'
    AND provider='ari' AND is_default_outbound IS TRUE \gset
  SELECT 1 / (( (SELECT count(*) FROM telephony_configurations WHERE organization_id=:music_org)=1
    AND EXISTS (SELECT 1 FROM telephony_phone_numbers WHERE organization_id=:music_org
      AND address_normalized=:'did' AND telephony_configuration_id=:music_config
      AND is_active AND is_default_caller_id)
    AND (SELECT count(*) FROM telephony_phone_numbers WHERE organization_id=:music_org)=1
    AND EXISTS (SELECT 1 FROM organization_configurations WHERE organization_id=:music_org
      AND key='MODEL_CONFIGURATION_V2' AND encode(sha256(convert_to(value::jsonb::text,'UTF8')),'hex')=:'model_sha')
  )::int);
  SELECT 1 / ((EXISTS (
    SELECT 1 FROM telephony_configurations m JOIN telephony_configurations s ON s.id=:source_ari
    WHERE m.id=:music_config
      AND m.credentials::jsonb = jsonb_strip_nulls(jsonb_build_object(
        'provider','ari','ari_endpoint',s.credentials->>'ari_endpoint',
        'app_name',s.credentials->>'app_name','app_password',s.credentials->>'app_password',
        'ws_client_name',s.credentials->>'ws_client_name',
        'outbound_carrier','sipsmart',
        'from_numbers',jsonb_build_array(:'did'),'pool_numbers','[]'::jsonb))
  ))::int);
  \if :apply
    SELECT 1 / ((EXISTS (SELECT 1 FROM api_keys WHERE organization_id=:music_org
      AND name='Music application' AND key_hash=:'key_hash' AND is_active
      AND archived_at IS NULL AND created_by=:music_user))::int);
  \endif
\endif

\if :apply
  \if :fresh
    INSERT INTO users (provider_id,email,is_superuser,created_at)
    VALUES ('hoppwhistle-music','voice@music.netenroll.com',false,now())
    RETURNING id AS music_user \gset
    INSERT INTO organizations (provider_id,created_at)
    VALUES ('org_hoppwhistle-music',now()) RETURNING id AS music_org \gset
    INSERT INTO organization_users (user_id,organization_id) VALUES (:music_user,:music_org);
    UPDATE users SET selected_organization_id=:music_org WHERE id=:music_user;

    INSERT INTO organization_configurations (organization_id,key,value,created_at,updated_at)
    SELECT :music_org,'MODEL_CONFIGURATION_V2',value,now(),now()
    FROM organization_configurations WHERE id=:source_model;
    -- A small initial concurrency ceiling; never inherit a customer's quota.
    INSERT INTO organization_configurations (organization_id,key,value,created_at,updated_at)
    VALUES (:music_org,'CONCURRENT_CALL_LIMIT','{"value":1}'::json,now(),now());

    INSERT INTO telephony_configurations (organization_id,name,provider,credentials,is_default_outbound,created_at,updated_at)
    SELECT :music_org,'Music approved SIPSmart','ari',jsonb_strip_nulls(jsonb_build_object(
        'provider','ari','ari_endpoint',credentials->>'ari_endpoint',
        'app_name',credentials->>'app_name','app_password',credentials->>'app_password',
        'ws_client_name',credentials->>'ws_client_name',
        'outbound_carrier','sipsmart',
        'from_numbers',jsonb_build_array(:'did'),'pool_numbers','[]'::jsonb
      ))::json,true,now(),now()
    FROM telephony_configurations WHERE id=:source_ari
    RETURNING id AS music_config \gset

    INSERT INTO telephony_phone_numbers
    (organization_id,telephony_configuration_id,address,address_normalized,address_type,country_code,
     label,inbound_workflow_id,inbound_routing_group_id,is_active,is_default_caller_id,created_at,updated_at)
    VALUES (:music_org,:music_config,:'did',:'did','pstn','US','Music approved number',NULL,NULL,true,true,now(),now());

    INSERT INTO api_keys (organization_id,name,key_hash,key_prefix,is_active,created_by,created_at)
    VALUES (:music_org,'Music application',:'key_hash',:'key_prefix',true,:music_user,now());
  \endif
  COMMIT;
  \echo 'Music workspace ready (application key stays in the operator-owned file)'
\else
  ROLLBACK;
  \echo 'DRY RUN: no writes performed'
\endif
\set QUIET off
SELECT :music_user AS music_user_id,:music_org AS music_organization_id,:music_config AS music_config_id,:'fresh'::boolean AS would_create;

