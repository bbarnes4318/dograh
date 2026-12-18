-- SQL fixture test: run ONLY in a local, empty database named music_voice_test.
-- psql -X -d music_voice_test -f deploy/music/test_workspace.sql
\set ON_ERROR_STOP on
SELECT 1 / ((current_database()='music_voice_test')::int);
CREATE TEMP TABLE organizations (id serial PRIMARY KEY, provider_id text UNIQUE, created_at timestamptz);
CREATE TEMP TABLE users (id serial PRIMARY KEY, provider_id text UNIQUE, email text UNIQUE,
  is_superuser boolean, password_hash text, selected_organization_id int, created_at timestamptz);
CREATE TEMP TABLE organization_users (user_id int, organization_id int, PRIMARY KEY(user_id,organization_id));
CREATE TEMP TABLE organization_configurations (id serial PRIMARY KEY, organization_id int, key text,
  value json, created_at timestamptz, updated_at timestamptz, UNIQUE(organization_id,key));
CREATE TEMP TABLE telephony_configurations (id serial PRIMARY KEY, organization_id int, name text,
  provider text, credentials json, is_default_outbound bool, created_at timestamptz, updated_at timestamptz);
CREATE TEMP TABLE telephony_phone_numbers (organization_id int, telephony_configuration_id int,
  address text, address_normalized text, address_type text, country_code text, label text,
  inbound_workflow_id int, inbound_routing_group_id int, is_active bool, is_default_caller_id bool,
  created_at timestamptz, updated_at timestamptz);
CREATE TEMP TABLE api_keys (organization_id int, name text, key_hash text, key_prefix text,
  is_active bool, created_by int, created_at timestamptz, archived_at timestamptz);
CREATE TEMP TABLE integrations (organization_id int, connection_details json);
CREATE TEMP TABLE external_credentials (organization_id int, credential_data json);
INSERT INTO organizations(provider_id) VALUES ('approved-source');
INSERT INTO users(provider_id,email,is_superuser,selected_organization_id) VALUES ('source','source@example.test',false,1);
INSERT INTO organization_users VALUES (1,1);
INSERT INTO organization_configurations(organization_id,key,value) VALUES
  (1,'MODEL_CONFIGURATION_V2','{"approved":"fixture"}'),
  (1,'INBOUND_ROUTING_LINKED_WORKSPACES','{"workspaces":[{"organization_id":99}]}'),
  (1,'ORGANIZATION_PREFERENCES','{"test_phone_number":"+12025550100"}');
INSERT INTO telephony_configurations(organization_id,name,provider,credentials,is_default_outbound)
VALUES (1,'source','ari','{"ari_endpoint":"http://fixture","app_name":"shared","app_password":"fixture","outbound_carrier":"sipsmart","from_numbers":["+12025550100"],"pool_numbers":[],"external_pbx":{"private":"never-copy"}}',true);
INSERT INTO telephony_phone_numbers(organization_id,telephony_configuration_id,address,address_normalized)
VALUES (1,1,'+12025550100','+12025550100');
INSERT INTO integrations VALUES (1,'{"private":"never-copy"}');
INSERT INTO external_credentials VALUES (1,'{"private":"never-copy"}');
SELECT encode(sha256(convert_to(credentials::jsonb::text,'UTF8')),'hex') AS ari_sha FROM telephony_configurations WHERE id=1 \gset
SELECT encode(sha256(convert_to(value::jsonb::text,'UTF8')),'hex') AS model_sha FROM organization_configurations WHERE key='MODEL_CONFIGURATION_V2' \gset
\set source_provider approved-source
\set ari_id 1
\set did +12025550101
\set apply false
\ir ../../scripts/provision_music_workspace.sql
SELECT 1 / (((SELECT count(*) FROM organizations)=1 AND (SELECT count(*) FROM users)=1)::int);
\set apply true
\set key_hash fixture-hash
\set key_prefix dgr_fake
\ir ../../scripts/provision_music_workspace.sql
\ir ../../scripts/provision_music_workspace.sql
SELECT 1 / (((SELECT count(*) FROM organizations)=2
  AND (SELECT count(*) FROM users)=2
  AND (SELECT count(*) FROM api_keys)=1
  AND (SELECT count(*) FROM organization_users)=2
  AND (SELECT count(*) FROM integrations)=1
  AND (SELECT count(*) FROM external_credentials)=1
  AND (SELECT count(*) FROM telephony_phone_numbers)=2
  AND (SELECT count(*) FROM telephony_configurations)=2
  AND (SELECT count(*) FROM organization_configurations WHERE organization_id=2)=2
  AND (SELECT credentials->>'outbound_carrier' = 'sipsmart' FROM telephony_configurations WHERE organization_id=2)
  AND (SELECT credentials->'external_pbx' IS NULL FROM telephony_configurations WHERE organization_id=2)
  AND (SELECT credentials::jsonb->'from_numbers' = '["+12025550101"]'::jsonb FROM telephony_configurations WHERE organization_id=2)
)::int);
\echo 'Music fixture plan, apply, rerun and isolation assertions passed'

