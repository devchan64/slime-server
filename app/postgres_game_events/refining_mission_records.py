"""현재 콘텐츠 정책을 재적용하지 않는 정제 임무 저장 기록의 구조 검증."""
from . import event_actions
import re
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator


MATERIAL = "material"
ESSENCE = "essence"


class RefiningMissionRecord(BaseModel):
    model_config=ConfigDict(strict=True,extra='forbid',frozen=True)
    playerId: Annotated[str,Field(min_length=1)]
    requestId: Annotated[str,Field(min_length=1)]
    status: event_actions.MissionStatus
    acceptedAt: Annotated[float,Field(ge=0,allow_inf_nan=False)]
    cancelledAt: Annotated[float,Field(ge=0,allow_inf_nan=False)] | None = None
    completedAt: Annotated[float,Field(ge=0,allow_inf_nan=False)] | None = None
    quote: dict

    @model_validator(mode='after')
    def validate_mission_record(self):
        if not self.playerId.strip() or not self.requestId.strip():
            raise ValueError('정제 임무 소유자·요청 ID가 비어 있습니다.')
        if self.status == event_actions.MISSION_ACTIVE and (self.cancelledAt is not None or self.completedAt is not None):
            raise ValueError('진행 중 임무에 종료 시각이 있습니다.')
        if self.status == event_actions.MISSION_CANCELLED and (self.cancelledAt is None or self.completedAt is not None):
            raise ValueError('취소 기록의 종료 시각이 올바르지 않습니다.')
        if self.status == event_actions.MISSION_COMPLETED and (self.completedAt is None or self.cancelledAt is not None):
            raise ValueError('완료 기록의 종료 시각이 올바르지 않습니다.')
        if any(current_terminal_time is not None and current_terminal_time<self.acceptedAt for current_terminal_time in (self.cancelledAt,self.completedAt)):
            raise ValueError('정제 임무 종료 시각이 수락보다 빠릅니다.')
        if (set(self.quote)!={'definitionSnapshot','cityPolicyVersion','deposit','refining','rewardP'}
                or not isinstance(self.quote['definitionSnapshot'],dict)
                or not isinstance(self.quote['definitionSnapshot'].get('missionId'),str)
                or not self.quote['definitionSnapshot']['missionId'].strip()):
            raise ValueError('정제 임무 견적 기록이 올바르지 않습니다.')
        validate_saved_mission_quote(self.quote)
        return self


REFINING_RECORDS_ADAPTER=TypeAdapter(dict[Annotated[str,Field(min_length=1)],RefiningMissionRecord])


def read_refining_mission_records(current_player_data,current_player_identifier):
    current_raw_records=current_player_data.get('refiningMissions',{})
    current_validated_records=REFINING_RECORDS_ADAPTER.validate_python(current_raw_records,strict=True)
    for current_request_identifier,current_mission_record in current_validated_records.items():
        if current_mission_record.playerId!=current_player_identifier or current_mission_record.requestId!=current_request_identifier:
            raise ValueError('정제 임무 소유자 또는 요청 ID가 일치하지 않습니다.')
    return current_raw_records


def validate_saved_mission_quote(current_saved_quote):
    """현재 가격표를 참조하지 않고 저장된 계약 값 사이의 불변식을 검사한다."""
    current_definition_snapshot=current_saved_quote['definitionSnapshot']
    current_deposit_snapshot=current_saved_quote['deposit']
    current_refining_snapshot=current_saved_quote['refining']
    if (type(current_deposit_snapshot) is not dict or type(current_refining_snapshot) is not dict
            or set(current_deposit_snapshot)!={'policyVersion','guildPriceVersion','items','collectionValueP','depositP'}
            or set(current_refining_snapshot) not in (
                {'policyVersion','grade','outputQuantity','inputQuantity','costP','durationSeconds','catalogVersion','recipeVersion','collectionId','outputMaterial'},
                {'policyVersion','grade','outputQuantity','inputQuantity','costP','durationSeconds','catalogVersion','recipeVersion','collectionId','outputMaterial','processingMethod'})):
        raise ValueError('담보 또는 정제 견적 필드가 올바르지 않습니다.')
    if 'processingMethod' in current_refining_snapshot and current_refining_snapshot['processingMethod'] not in ('refining','smelting'):
        raise ValueError('저장된 가공 방식이 올바르지 않습니다.')
    current_positive_numbers=[current_saved_quote['cityPolicyVersion'],current_saved_quote['rewardP'],
        *[current_deposit_snapshot[current_field_name] for current_field_name in ('policyVersion','guildPriceVersion','collectionValueP','depositP')],
        *[current_refining_snapshot[current_field_name] for current_field_name in ('policyVersion','outputQuantity','inputQuantity','costP','durationSeconds','catalogVersion','recipeVersion')]]
    if any(type(current_numeric_value) is not int or current_numeric_value<1 for current_numeric_value in current_positive_numbers):
        raise ValueError('담보 견적의 수량·비용·버전은 양의 정수여야 합니다.')
    current_deposit_items=current_deposit_snapshot['items']
    if type(current_deposit_items) is not list or len(current_deposit_items)!=1:
        raise ValueError('정제 임무는 정의된 입력 수집품 하나를 위탁해야 합니다.')
    current_deposit_item=current_deposit_items[0]
    if (type(current_deposit_item) is not dict or set(current_deposit_item)!={'collectionId','quantity','unitPriceP'}
            or any(type(current_deposit_item[current_field_name]) is not int or current_deposit_item[current_field_name]<1 for current_field_name in ('quantity','unitPriceP'))):
        raise ValueError('위탁 수집품 단가·수량 기록이 올바르지 않습니다.')
    if (current_deposit_snapshot['collectionValueP']!=current_deposit_item['quantity']*current_deposit_item['unitPriceP']
            or current_deposit_snapshot['depositP']!=2*current_deposit_snapshot['collectionValueP']):
        raise ValueError('저장된 담보금이 수집품 가치의 2배와 일치하지 않습니다.')
    if (current_deposit_item['collectionId']!=current_refining_snapshot['collectionId']
            or current_refining_snapshot['collectionId']!=current_definition_snapshot.get('collectionId')
            or current_deposit_item['quantity']!=current_refining_snapshot['inputQuantity']
            or current_refining_snapshot['outputQuantity']!=current_definition_snapshot.get('quantity')
            or current_refining_snapshot['grade'] not in ('low','medium','high')
            or current_refining_snapshot['grade']!=current_definition_snapshot.get('grade')
            or current_saved_quote['rewardP']!=current_definition_snapshot.get('rewardP')):
        raise ValueError('임무 정의와 위탁·정제·보수 기록이 일치하지 않습니다.')
    current_output_material=current_refining_snapshot['outputMaterial']
    if (type(current_output_material) is not dict or set(current_output_material) not in ({'materialId','name','englishName'},
                {'materialId','name','englishName','materialKind','essenceAttribute'},
                {'materialId','name','englishName','materialKind','essenceAttribute','weightG'})
            or (current_output_material.get('weightG') is not None and
                (type(current_output_material['weightG']) is not int or current_output_material['weightG'] < 1))
            or any(type(current_output_material[current_field_name]) is not str or not current_output_material[current_field_name].strip()
                for current_field_name in ('materialId','name','englishName'))):
        raise ValueError('정제 결과 재료 기록이 올바르지 않습니다.')

    if 'materialKind' in current_output_material:
        current_material_kind = current_output_material['materialKind']
        current_essence_attribute = current_output_material['essenceAttribute']
        if (current_material_kind not in ('material','essence')
                or (current_material_kind == MATERIAL and current_essence_attribute is not None)
                or (current_material_kind == ESSENCE and (type(current_essence_attribute) is not str
                    or re.fullmatch(r'[a-z][a-z0-9-]*', current_essence_attribute) is None
                    or not current_output_material['name'].endswith('정수')))):
            raise ValueError('저장된 가공재 종류와 정수 속성이 일치하지 않습니다.')
