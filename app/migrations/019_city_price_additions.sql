-- 정기 집계 원본을 유지하고 추가 시점에 확정한 도시별 계산 근거를 보관한다.
CREATE TABLE game.city_price_additions (
    snapshot_start double precision NOT NULL REFERENCES game.city_tax_snapshots(starts_at),
    city_id text NOT NULL CHECK (city_id <> ''),
    observed_at double precision NOT NULL CHECK (observed_at >= snapshot_start),
    city_counts jsonb NOT NULL CHECK (jsonb_typeof(city_counts) = 'object' AND city_counts ? city_id),
    rate integer NOT NULL CHECK (rate BETWEEN 10000 AND 30000),
    PRIMARY KEY (snapshot_start, city_id)
);
