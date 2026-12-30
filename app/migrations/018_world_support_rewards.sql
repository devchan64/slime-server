-- 기존 계정 보상은 스토리 범위로 유지한다. 수령·만료 후에도 범위는 영수증 대조에 쓴다.
ALTER TABLE game.account_rewards
    ADD COLUMN reward_scope jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN raw_origins jsonb,
    ADD CONSTRAINT account_reward_origins CHECK (
        (reward_scope = '{}' AND raw_origins IS NULL)
        OR (reward_scope <> '{}' AND jsonb_typeof(reward_scope) = 'object'
            AND reward_scope ?& ARRAY['worldId','worldSeasonId']
            AND ((status = 'STORED' AND raw_origins IS NOT NULL AND jsonb_typeof(raw_origins) = 'array')
              OR (status <> 'STORED' AND raw_origins IS NULL)))
    );
