"""시설 업무의 시민권 경계를 검사한다. 인증·품목 거래·기능 자격은 호출자가 별도 검사한다."""
from app.domain import facility_codes
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from .content import CITY_FACILITY_CATALOG, CityCatalogIdentifier, resolve_city_facility
from .content import MATERIAL_DEFINITION_CATALOG

SELL_MATERIAL = "sell_material"
CITIZENSHIP_TIME_ADAPTER = TypeAdapter(Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)])
FACILITY_OPERATION_ADAPTER = TypeAdapter(Literal[
    'citizenship_desk', SELL_MATERIAL, 'buy_goods', 'sell_goods', 'open_shop', 'manage_shop',
    'craft_equipment', 'craft_consumable', 'craft_material', 'refine_material', 'repair_equipment', 'recruit_party', 'accept_quest', 'complete_main_quest',
])
GUILD_ONLY_OPERATIONS = frozenset({'citizenship_desk', 'recruit_party'})
WORKSHOP_ONLY_OPERATIONS = frozenset({'craft_equipment', 'craft_consumable', 'craft_material', 'refine_material', 'repair_equipment'})


class CitizenshipAccessRecord(BaseModel):
    """이미 발급 확정된 서버 원장 사본만 받는다. 결제 요청이나 클라이언트 입력이 아니다."""
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    playerId: Annotated[str, Field(min_length=1, pattern=r'\S')]
    cityId: CityCatalogIdentifier
    source: Literal['initial', 'purchase']
    startsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    expiresAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]

    @model_validator(mode='after')
    def validate_citizenship_access_record(self):
        if self.cityId not in CITY_FACILITY_CATALOG.cities:
            raise ValueError('시민권의 등록 도시가 없습니다.')
        if self.expiresAt <= self.startsAt:
            raise ValueError('시민권 만료 시각은 시작 시각보다 늦어야 합니다.')
        return self


CITIZENSHIP_RECORD_ADAPTER = TypeAdapter(list[CitizenshipAccessRecord])


def require_facility_citizenship(current_player_identifier, current_facility_identifier,
        requested_operation_identifier, confirmed_citizenship_records, current_server_timestamp,
        *, sale_material_identifier=None):
    """잠금 이후 서버 시각으로 검사한다. 통과는 시민권 조건 충족이며 업무 실행 승인이 아니다."""
    current_facility_definition = resolve_city_facility(current_facility_identifier)
    if not isinstance(current_player_identifier, str) or not current_player_identifier.strip():
        raise ValueError('시설 이용 플레이어가 올바르지 않습니다.')
    current_operation_identifier = FACILITY_OPERATION_ADAPTER.validate_python(requested_operation_identifier, strict=True)
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
    current_citizenship_records = CITIZENSHIP_RECORD_ADAPTER.validate_python(confirmed_citizenship_records, strict=True)
    if current_operation_identifier in GUILD_ONLY_OPERATIONS and current_facility_definition.kind != facility_codes.GUILD:
        raise ValueError('모험가 길드에서만 제공하는 업무입니다.')
    if current_operation_identifier in WORKSHOP_ONLY_OPERATIONS and current_facility_definition.kind != facility_codes.WORKSHOP:
        raise ValueError('공방에서만 제공하는 업무입니다.')
    if current_operation_identifier == SELL_MATERIAL:
        from .content import REFINED_MATERIAL_DEFINITIONS
        if not isinstance(sale_material_identifier, str) or sale_material_identifier not in MATERIAL_DEFINITION_CATALOG.materials and sale_material_identifier not in REFINED_MATERIAL_DEFINITIONS:
            raise ValueError('판매 대상이 등록된 재료가 아닙니다.')
    elif sale_material_identifier is not None:
        raise ValueError('재료 판매 외 업무에 재료 예외를 적용할 수 없습니다.')
    if current_facility_definition.kind == facility_codes.GUILD and current_operation_identifier in {'citizenship_desk','sell_material'}:
        return current_facility_definition
    for current_citizenship_record in current_citizenship_records:
        if (current_citizenship_record.playerId == current_player_identifier
                and current_citizenship_record.cityId == current_facility_definition.cityId
                and current_citizenship_record.startsAt <= current_validated_timestamp < current_citizenship_record.expiresAt):
            return current_facility_definition
    raise ValueError('해당 플레이어의 유효한 현지 시민권이 필요합니다.')
