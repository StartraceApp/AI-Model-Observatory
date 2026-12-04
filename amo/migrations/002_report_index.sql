ALTER TABLE replies ADD COLUMN reported TEXT GENERATED ALWAYS AS (json_extract(record,'$.reported_model')) VIRTUAL;
CREATE INDEX reported_idx ON replies(client,source,reported);
CREATE INDEX switch_idx ON replies(conversation_id,observed_at,id) WHERE reported IS NOT NULL;
