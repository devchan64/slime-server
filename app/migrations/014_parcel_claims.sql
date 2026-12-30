-- scopes는 원본 첨부와 같은 순서다. 발송 도구만 설정하며 만료 후에도 귀속 근거를 유지한다.
ALTER TABLE game.system_parcels ADD COLUMN attachment_scopes jsonb;
ALTER TABLE game.system_parcels ADD CONSTRAINT parcel_scope_count CHECK
    (attachment_scopes IS NULL OR (jsonb_typeof(attachment_scopes)='array' AND
     (status='EXPIRED' OR jsonb_array_length(attachment_scopes)=jsonb_array_length(attachments))));

-- 발송 당시 월드 귀속이 없는 전용 캐릭터의 기존 소포는 확인 대기로 이관한다.
UPDATE game.system_parcels p SET attachment_scopes=(
    SELECT jsonb_agg('{}'::jsonb) FROM jsonb_array_elements(p.attachments))
FROM game.story_characters c WHERE c.player_id=p.player_id AND p.status='STORED'
    AND (c.season_id='@world' OR c.season_id LIKE '@deleted:%');

CREATE TABLE game.parcel_claims (
    owner_id text NOT NULL,
    request_id uuid NOT NULL,
    parcel_id text NOT NULL REFERENCES game.system_parcels(id),
    player_id text NOT NULL REFERENCES game.players(id),
    command jsonb NOT NULL,
    receipt jsonb NOT NULL,
    PRIMARY KEY(owner_id,request_id),
    UNIQUE(parcel_id,owner_id,request_id)
);

CREATE TABLE game.parcel_claim_lines (
    parcel_id text NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal>0),
    owner_id text NOT NULL,
    request_id uuid NOT NULL,
    PRIMARY KEY(parcel_id,ordinal),
    FOREIGN KEY(parcel_id,owner_id,request_id) REFERENCES game.parcel_claims(parcel_id,owner_id,request_id)
);
