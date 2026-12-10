"""채널 주소의 알파벳 열·숫자 행을 정규화하고 2차원 좌표로 변환한다."""
import re

CHANNEL_ADDRESS_TEXT_PATTERN = re.compile(r'([a-zA-Z]+)([0-9]+)', re.ASCII)
CHANNEL_ADDRESS_COLUMN_BASE = 26
CHANNEL_ADDRESS_FIRST_LETTER = ord('a')


def decode_channel_address(current_address_text):
    if type(current_address_text) is not str:
        raise ValueError('채널 주소는 알파벳과 숫자로 구성된 문자열이어야 합니다.')
    current_address_match = CHANNEL_ADDRESS_TEXT_PATTERN.fullmatch(current_address_text)
    if current_address_match is None:
        raise ValueError('채널 주소는 a1·aa22처럼 알파벳 뒤에 숫자가 오는 형식이어야 합니다.')
    current_column_letters, current_row_digits = current_address_match.groups()
    current_row_number = int(current_row_digits)
    if current_row_number < 1:
        raise ValueError('채널 주소의 행 번호는 1 이상이어야 합니다.')
    current_column_number = 0
    for current_column_letter in current_column_letters.lower():
        current_column_number = current_column_number * CHANNEL_ADDRESS_COLUMN_BASE + ord(current_column_letter) - CHANNEL_ADDRESS_FIRST_LETTER + 1
    return current_column_number, current_row_number


def encode_channel_address(current_column_number, current_row_number):
    if any(type(current_coordinate_value) is not int or current_coordinate_value < 1
           for current_coordinate_value in (current_column_number, current_row_number)):
        raise ValueError('채널 주소의 열·행 좌표는 1 이상의 정수여야 합니다.')
    current_column_letters = []
    current_remaining_column = current_column_number
    while current_remaining_column:
        current_remaining_column, current_letter_offset = divmod(current_remaining_column - 1, CHANNEL_ADDRESS_COLUMN_BASE)
        current_column_letters.append(chr(CHANNEL_ADDRESS_FIRST_LETTER + current_letter_offset))
    return ''.join(reversed(current_column_letters)) + str(current_row_number)


def normalize_channel_address(current_address_text):
    return encode_channel_address(*decode_channel_address(current_address_text))
