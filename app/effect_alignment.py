def validate_effect_alignment_values(current_alignment_values,current_frame_count):
    import math
    import re
    if not isinstance(current_alignment_values,dict) or set(current_alignment_values)!={'texture','key','alpha','target','frames'}:
        raise ValueError('발광 정렬 필드 오류')
    for current_field_name in ('texture','key'):
        if not isinstance(current_alignment_values[current_field_name],str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,95}',current_alignment_values[current_field_name]):
            raise ValueError('발광 연결 식별자 오류')
    current_alpha_value=current_alignment_values['alpha']
    if type(current_alpha_value) not in (int,float) or not math.isfinite(current_alpha_value) or not 0<=current_alpha_value<=1:
        raise ValueError('발광 밝기는 0~1입니다.')
    if not isinstance(current_alignment_values['frames'],list) or len(current_alignment_values['frames'])!=current_frame_count:
        raise ValueError('발광 프레임 수가 일치하지 않습니다.')
    for current_rectangle_values in [current_alignment_values['target'],*current_alignment_values['frames']]:
        if not isinstance(current_rectangle_values,list) or len(current_rectangle_values)!=4 or any(type(current_coordinate_value) not in (int,float) or not math.isfinite(current_coordinate_value) or not 0<=current_coordinate_value<=1 for current_coordinate_value in current_rectangle_values):
            raise ValueError('정렬 사각형은 0~1의 좌·상·우·하 좌표입니다.')
        if current_rectangle_values[0]>=current_rectangle_values[2] or current_rectangle_values[1]>=current_rectangle_values[3]:
            raise ValueError('정렬 사각형의 폭·높이는 양수여야 합니다.')
    return current_alignment_values
