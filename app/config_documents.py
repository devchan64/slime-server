"""지정한 관리 YAML 문서만 읽는다. 전체 Game 카탈로그를 가져오지 않는다."""
from pathlib import Path
import re
import yaml

MANAGED_DOCUMENT_ID_PATTERN=re.compile(r'[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*\Z')


class UniqueMappingYamlLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    def construct_mapping(self,node,deep=False):
        current_mapping_record={}
        for current_key_node,current_value_node in node.value:
            current_field_name=self.construct_object(current_key_node,deep=deep)
            if not isinstance(current_field_name,str) or current_field_name in current_mapping_record:
                raise ValueError('YAML 키는 중복 없는 문자열이어야 합니다.')
            current_mapping_record[current_field_name]=self.construct_object(current_value_node,deep=deep)
        return current_mapping_record


def read_unique_yaml_document(current_document_path):
    current_document_path=Path(current_document_path)
    try:
        return yaml.load(current_document_path.read_text(encoding='utf-8'),Loader=UniqueMappingYamlLoader)
    except (OSError,ValueError,yaml.YAMLError) as current_document_error:
        raise ValueError(f'YAML 읽기 실패: {current_document_path}: {current_document_error}') from current_document_error


def read_managed_yaml_document(current_document_path):
    current_document_record=read_unique_yaml_document(current_document_path)
    if not isinstance(current_document_record,dict) or set(current_document_record)!={'managementId','data'}:
        raise ValueError(f'설정에는 managementId와 data만 필요합니다: {current_document_path}')
    current_management_identifier=current_document_record['managementId']
    if not isinstance(current_management_identifier,str) or not MANAGED_DOCUMENT_ID_PATTERN.fullmatch(current_management_identifier):
        raise ValueError(f'설정 관리 ID 형식이 올바르지 않습니다: {current_document_path}: {current_management_identifier!r}')
    if not isinstance(current_document_record['data'],(dict,list)):
        raise ValueError(f'설정 data는 매핑 또는 목록이어야 합니다: {current_document_path}')
    return current_management_identifier,current_document_record['data']


def read_managed_yaml_data(current_document_path):
    return read_managed_yaml_document(current_document_path)[1]
