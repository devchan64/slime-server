"""경계 방향을 보존하면서 연결 길이가 서로 다른 세계 지도를 배치한다."""

WORLD_LAYOUT_AXIS_DIRECTIONS = (('west', 'east'), ('north', 'south'))


def calculate_world_map_positions(current_map_definitions, current_origin_identifier='meadow'):
    if current_origin_identifier not in current_map_definitions:
        raise ValueError('월드맵 기준 지역이 없습니다.')
    current_reachable_identifiers = {current_origin_identifier}
    current_pending_identifiers = [current_origin_identifier]
    for current_map_identifier in current_pending_identifiers:
        for current_connection_record in current_map_definitions[current_map_identifier]['connections']:
            current_target_identifier = current_connection_record['target']
            if current_target_identifier not in current_map_definitions:
                raise ValueError('월드맵 연결 대상이 없습니다.')
            if current_target_identifier not in current_reachable_identifiers:
                current_reachable_identifiers.add(current_target_identifier)
                current_pending_identifiers.append(current_target_identifier)
    if current_reachable_identifiers != set(current_map_definitions):
        raise ValueError('월드맵에 연결되지 않은 맵이 있습니다.')
    current_axis_positions = []
    for current_negative_direction, current_positive_direction in WORLD_LAYOUT_AXIS_DIRECTIONS:
        current_group_parents = {current_map_identifier:current_map_identifier for current_map_identifier in current_map_definitions}
        def resolve_layout_group(current_map_identifier):
            while current_group_parents[current_map_identifier] != current_map_identifier:
                current_map_identifier = current_group_parents[current_map_identifier]
            return current_map_identifier
        for current_map_identifier,current_map_definition in current_map_definitions.items():
            for current_connection_record in current_map_definition['connections']:
                if current_connection_record['direction'] not in (current_negative_direction,current_positive_direction):
                    current_group_parents[resolve_layout_group(current_connection_record['target'])] = resolve_layout_group(current_map_identifier)
        current_order_edges = set()
        for current_map_identifier,current_map_definition in current_map_definitions.items():
            for current_connection_record in current_map_definition['connections']:
                if current_connection_record['direction'] == current_positive_direction:
                    current_order_edges.add((resolve_layout_group(current_map_identifier),resolve_layout_group(current_connection_record['target'])))
                elif current_connection_record['direction'] == current_negative_direction:
                    current_order_edges.add((resolve_layout_group(current_connection_record['target']),resolve_layout_group(current_map_identifier)))
        current_remaining_groups = {resolve_layout_group(current_map_identifier) for current_map_identifier in current_map_definitions}
        current_group_positions = {}
        while current_remaining_groups:
            current_available_groups = sorted(current_group_identifier for current_group_identifier in current_remaining_groups
                if not any(current_edge_target == current_group_identifier and current_edge_source in current_remaining_groups
                    for current_edge_source,current_edge_target in current_order_edges))
            if not current_available_groups:
                raise ValueError('월드맵의 연결 방향과 상대 배치가 충돌합니다.')
            # 서로 독립된 행·열도 다른 위치를 받아 지역 카드의 겹침을 방지한다.
            for current_group_identifier in current_available_groups:
                current_group_positions[current_group_identifier] = len(current_group_positions)
                current_remaining_groups.remove(current_group_identifier)
        current_origin_position = current_group_positions[resolve_layout_group(current_origin_identifier)]
        current_axis_positions.append({current_map_identifier:current_group_positions[resolve_layout_group(current_map_identifier)]-current_origin_position
            for current_map_identifier in current_map_definitions})
    current_map_positions = {current_map_identifier:(current_axis_positions[0][current_map_identifier],current_axis_positions[1][current_map_identifier])
        for current_map_identifier in current_map_definitions}
    if len(set(current_map_positions.values())) != len(current_map_positions):
        raise ValueError('월드맵의 서로 다른 맵 배치가 겹칩니다.')
    return current_map_positions
