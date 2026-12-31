"""이미 생성된 별도 로그인 역할에 API와 worker 권한을 나누어 부여한다."""
import argparse

from psycopg import sql

from app.db import connect
from app.postgres_accounts import grant_auth_role


def grant_game_roles(db, api, worker):
    if api == worker:
        raise ValueError("API와 worker에 서로 다른 역할을 지정하세요.")
    grant_auth_role(db, api)
    db.execute("""CREATE OR REPLACE VIEW game.live_auto_connections AS
        SELECT t.player,t.generation,t.hash FROM game.tickets t
        JOIN game_auth.accounts a ON a.generation=t.generation AND a.enabled
        JOIN game_auth.sessions s USING(account_id)
        LEFT JOIN game.story_characters r ON r.owner_id=a.account_id AND r.selected
        WHERE t.hash LIKE 'auto:%' AND t.expires>extract(epoch FROM clock_timestamp())
          AND s.generation=a.generation AND s.expires_at>clock_timestamp()
          AND coalesce(r.player_id,a.account_id)=t.player""")
    for role, grants in (
        (api, (
            "SELECT, INSERT ON game.world_inheritance_choices",
            "SELECT, INSERT ON game.world_shop_orders",
            "SELECT, INSERT ON game.parcel_claims,game.parcel_claim_lines",
            "INSERT ON game.world_equipment_transfers",
            "UPDATE(retired_at) ON game.equipment_instances",
            "SELECT(equipment) ON game.world_equipment_snapshots",
            "SELECT ON game.world_season_awards",
            "SELECT(world_id,season_id,owner_id,player_id,frozen_at,candidates,usage_under_review) ON game.world_equipment_snapshots",
            "SELECT, INSERT ON game.world_season_evidence",
            "SELECT, INSERT ON game.world_equipment_use",
            "SELECT, INSERT ON game.world_tool_use",
            "SELECT ON game.world_equipment_transfers",
            "SELECT ON game.world_seasons",
            "SELECT(world_id,target_season_id,player_id,started_at,restored_at) ON game.world_choice_outages",
            "SELECT(world_id,season_id,target_season_id,player_id,resolved_at,candidates) ON game.world_equipment_reviews",
            "SELECT ON game.story_reward_allocations, game.story_reward_issuances, game.story_reward_issuance_approvals",
            "SELECT, UPDATE(balance_p) ON game.story_reward_budgets",
            "SELECT, INSERT, UPDATE(status,paid_at) ON game.story_reward_payments",
            "SELECT, INSERT ON game.substitute_hunt_receipts",
            "SELECT, INSERT, DELETE, UPDATE(acknowledged_at) ON game.direct_messages",
            "SELECT, INSERT ON game.direct_message_requests",
            "SELECT, INSERT, DELETE ON game.direct_message_blocks",
            "USAGE ON SEQUENCE game.direct_messages_id_seq",
            "SELECT, INSERT ON game.account_costumes",
            "SELECT, UPDATE(status,claimed_at,claim_receipt) ON game.system_parcels",
            "SELECT, INSERT ON game.guild_material_sales",
            "SELECT ON game.city_tax_snapshots, game.city_price_additions",
            "SELECT ON game.live_auto_connections, game.hunt_ledger",
            "SELECT ON game.story_characters, game.channel_directory, game.worker_release_status",
            "SELECT ON game.cognito_players, game.equipment_instances, game.account_rewards",
            "INSERT(owner_id,season_id,player_id) ON game.story_characters",
            "UPDATE(selected,season_id) ON game.story_characters",
            "UPDATE(open_world_player_id, music_volume) ON game.cognito_players",
            "INSERT, UPDATE(equipped_slot,reservation_id,state_version,current_durability,max_durability) ON game.equipment_instances",
            "SELECT, INSERT ON game.equipment_history",
            "SELECT, INSERT, UPDATE(claimed_at) ON game.refining_contracts, game.material_craft_contracts, game.consumable_craft_contracts, game.equipment_repair_contracts",
            "SELECT, INSERT, UPDATE(claimed_at,instance_id) ON game.equipment_craft_contracts",
            "SELECT, INSERT, UPDATE(revision,saved_at,payload) ON game.player_save_slots",
            "SELECT, INSERT ON game.player_restore_requests",
            "SELECT, INSERT ON game.channels, game.commands",
            "SELECT, INSERT ON game.borrowed_formation_operations, game.party_reward_settlements, game.guild_support_rewards",
            "INSERT, UPDATE(status,claimed_at,materials,raw_origins) ON game.account_rewards",
            "SELECT, INSERT, DELETE ON game.guild_recruitments",
            "SELECT, INSERT, UPDATE(health_state,equipment_state,expires_at) ON game.player_loans",
            "INSERT ON game.party_loan_releases",
            "UPDATE(head,channel,epoch,seen) ON game.players",
            "UPDATE(data) ON game.channels",
            "INSERT ON game.rewards, game.hunt_ledger",
            "USAGE ON SEQUENCE game.hunt_ledger_id_seq",
            "SELECT, INSERT ON game.events",
            "SELECT, INSERT, DELETE ON game.tickets, game.chat_tickets",
            "SELECT, INSERT, UPDATE(data) ON game.players, game.battles",
            "SELECT, DELETE ON game.battle_preparation_deadlines",
        )),
        (worker, (
            "SELECT(world_id,target_season_id,owner_id) ON game.world_inheritance_choices",
            "SELECT, INSERT ON game.world_season_starts",
            "SELECT ON game.world_equipment_snapshots",
            "SELECT ON game.world_tool_use",
            "UPDATE(channel,epoch) ON game.players",
            "INSERT(id,owner_player_id,definition_id,definition_version,definition_snapshot,"
            "current_durability,max_durability,created_at,origin_contract_id) ON game.equipment_instances",
            "UPDATE(retired_at,equipped_slot) ON game.equipment_instances",
            "SELECT(owner_player_id), DELETE ON game.guild_recruitments",
            "SELECT, INSERT ON game.world_season_awards",
            "INSERT ON game.world_equipment_snapshots",
            "SELECT, UPDATE(claimed_at) ON game.refining_contracts, game.material_craft_contracts, "
            "game.consumable_craft_contracts, game.equipment_repair_contracts",
            "SELECT, UPDATE(claimed_at,instance_id) ON game.equipment_craft_contracts",
            "UPDATE(reservation_id,max_durability) ON game.equipment_instances",
            "SELECT, INSERT ON game.world_season_evidence",
            "SELECT, INSERT ON game.world_equipment_use",
            "SELECT ON game.world_equipment_transfers",
            "SELECT ON game.world_seasons",
            "SELECT(world_id,target_season_id,player_id,started_at,restored_at) ON game.world_choice_outages",
            "SELECT(world_id,season_id,target_season_id,player_id,resolved_at,candidates) ON game.world_equipment_reviews",
            # 자동전투 이벤트에도 도착 보상 상태를 표시한다. 지급과 변경은 API가 담당한다.
            "SELECT(player_id,story_id,scene_id,beat_index,amount_p,status,budget_id) ON game.story_reward_payments",
            "SELECT(id,expires_at), DELETE ON game.direct_messages",
            "SELECT(sender_id,request_id,expires_at), DELETE ON game.direct_message_requests",
            "SELECT(id,status,expires_at,attachment_scopes,attachments), UPDATE(status,attachments) ON game.system_parcels",
            "SELECT(parcel_id,ordinal) ON game.parcel_claim_lines",
            "SELECT, INSERT ON game.city_tax_snapshots, game.city_price_additions",
            "SELECT ON game.live_auto_connections, game.hunt_ledger",
            "SELECT(player_id) ON game.cognito_players",
            "SELECT(player_id,owner_id,season_id) ON game.story_characters",
            "SELECT, UPDATE(current_durability,state_version) ON game.equipment_instances",
            "INSERT ON game.equipment_history, game.events, game.rewards, game.hunt_ledger",
            "SELECT(player,epoch,seq,created), DELETE ON game.events",
            "SELECT, INSERT, UPDATE(min_retained_sequence), DELETE ON game.event_retention",
            "SELECT(expires), DELETE ON game.tickets, game.chat_tickets",
            "USAGE ON SEQUENCE game.hunt_ledger_id_seq",
            "SELECT, INSERT ON game.party_reward_settlements, game.guild_support_rewards",
            "INSERT, SELECT(id,owner_id,content_hash,source_key) ON game.account_rewards",
            "UPDATE(health_state,equipment_state) ON game.player_loans",
            "SELECT ON game.channel_directory",
            "SELECT, UPDATE(expires_at) ON game.player_loans",
            "SELECT(id,status,expires_at), UPDATE(status,materials,raw_origins) ON game.account_rewards",
            "INSERT ON game.party_loan_releases",
            "UPDATE(head) ON game.players",
            "SELECT, UPDATE(data) ON game.channels, game.players, game.battles",
            "SELECT, UPDATE(result) ON game.commands",
            "SELECT, INSERT, UPDATE ON game.channel_jobs",
            "SELECT, INSERT, UPDATE, DELETE ON game.worker_release_status",
        )),
    ):
        for grant in ("USAGE ON SCHEMA game", *grants):
            db.execute(sql.SQL("GRANT " + grant + " TO {}").format(sql.Identifier(role)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", required=True)
    parser.add_argument("--worker", required=True)
    args = parser.parse_args()
    with connect() as connection:
        grant_game_roles(connection, args.api, args.worker)
