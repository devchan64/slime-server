"""제한된 연습 동작의 순서를 판정한다. 전투 명령과 자원 소비는 호출하지 않는다."""
from uuid import uuid4

from app.domain import rule_codes
from app.domain.learning_record import fingerprint
from app.domain.action_learning import ACTION_IDS, OPPORTUNITIES, RECIPIENT, SELECTED
from app.domain.skill_loadout import ActionSource, LEARNED_ACTIONS, RULE_VERSION, SOURCE_KIND
from app.domain.rule_errors import require

DRILLS = "actionDrills"
STEPS = "steps"
NAMES = "names"
FACILITY = "facilityId"
LOCATIONS = "facilityNames"
LANGUAGES = ("ko", "en")
DEMONSTRATION = "demonstration"
EDITION = "cardEdition"
CARD = "cardId"
MOVE_IDS = "practiceMoveIds"
MAX_STEPS = 8
CARD_RECEIPTS = "skillCardReceipts"
GUIDE = "practiceGuide"


def validate_drills(drills, lessons):
    if not isinstance(drills, dict):
        raise ValueError("실습 목록을 확인하세요.")
    for action, routes in drills.items():
        rule = lessons.rules.get(action)
        if not rule or not isinstance(routes, dict) or not routes:
            raise ValueError(f"실습 대상 오류 {action}")
        for source, spec in routes.items():
            if (source not in (ActionSource.CARD, ActionSource.LESSON)
                    or source not in rule.routes or not isinstance(spec, dict)):
                raise ValueError(f"실습 경로 오류 {action}")
            labels = [spec.get(NAMES)]
            if source == ActionSource.LESSON:
                if not isinstance(spec.get(FACILITY), str) or not spec[FACILITY].strip():
                    raise ValueError(f"교습처 누락 {action}")
                labels.append(spec.get(LOCATIONS))
            elif FACILITY in spec:
                raise ValueError(f"독습은 교습처를 지정할 수 없습니다. {action}")
            steps = spec.get(STEPS)
            if (not isinstance(steps, list) or not 2 <= len(steps) <= MAX_STEPS
                    or not all(isinstance(step, dict) for step in steps)):
                raise ValueError(f"실습 순서 오류 {action}")
            for lang in LANGUAGES:
                if any(not isinstance(label, dict) or not isinstance(label.get(lang), str)
                       or not label[lang].strip() for label in labels + steps):
                    raise ValueError(f"실습 문구 누락 {action}")
                if len({step[lang].strip() for step in steps}) != len(steps):
                    raise ValueError(f"구분할 수 없는 연습 동작 {action}")


def pending_event(data, policy, recipient, action, source):
    """독습은 카드 소비 시점에 함께 저장한 판본과 대상이 일치해야 한다."""
    offers = data.get(OPPORTUNITIES, {})
    if source == ActionSource.CARD:
        for event, receipt in data.get(CARD_RECEIPTS, {}).items():
            guide = receipt.get(GUIDE)
            if (not guide or guide[RECIPIENT] != recipient or guide[RULE_VERSION] != policy.version
                    or guide[ACTION_IDS] != [action] or guide[SOURCE_KIND] != source
                    or policy.exercises.get(guide[CARD], {}).get(guide[EDITION]) != action):
                continue
            offer = offers.get(event, guide)
            if SELECTED not in offer and all(offer.get(k) == value for k, value in guide.items()):
                return event
        return None
    for event, offer in offers.items():
        if (offer[SOURCE_KIND] == source and offer[RECIPIENT] == recipient and SELECTED not in offer
                and offer[RULE_VERSION] == policy.version and offer[ACTION_IDS] == [action]):
            return event
    return None


def choices(data, policy, recipient):
    if not policy:
        return []
    result = []
    for action, routes in policy.drills.items():
        if action in data[LEARNED_ACTIONS] or not policy.lessons.eligible(data, action):
            continue
        for source, spec in routes.items():
            event = pending_event(data, policy, recipient, action, source)
            if source == ActionSource.CARD and not event:
                continue
            offer = data.get(OPPORTUNITIES, {}).get(event, {})
            shown = offer.get(DEMONSTRATION) == fingerprint(spec) and len(offer.get(MOVE_IDS, [])) == len(spec[STEPS])
            result.append(dict(actionId=action, sourceKind=source, names=spec[NAMES],
                               facilityId=spec.get(FACILITY), facilityNames=spec.get(LOCATIONS),
                               eventId=event if shown else None,
                               steps=[dict(moveId=key, names=label) for key, label in
                                      zip(offer[MOVE_IDS], spec[STEPS], strict=True)] if shown else []))
    return result


def practice(data, policy, recipient, request_id, action, source, facility, event, moves):
    """소유자·장소·시범·재현 순서를 확인한다. 실패한 실습은 같은 시범부터 다시 시도한다."""
    spec = policy.drills.get(action, {}).get(source) if policy else None
    require(spec and action not in data[LEARNED_ACTIONS], rule_codes.SKILL_ACTION_UNAVAILABLE,
            "실습할 수 없는 동작입니다.")
    require(spec.get(FACILITY) == facility, rule_codes.FACILITY_ACCESS_REQUIRED, "교습처를 확인하세요.")
    require(policy.lessons.eligible(data, action), rule_codes.SKILL_GROWTH_REQUIRED, "실습 조건을 확인하세요.")
    current = pending_event(data, policy, recipient, action, source)
    digest = fingerprint(spec)
    if event is None:
        require(not moves, rule_codes.INVALID_STATE, "시범을 먼저 확인하세요.")
        if not current:
            require(source == ActionSource.LESSON, rule_codes.SKILL_ACTION_UNAVAILABLE, "교본 기록을 확인하세요.")
            current = request_id
            policy.lessons.offer(data, recipient, source, current, [action])
        if source == ActionSource.CARD and current not in data.get(OPPORTUNITIES, {}):
            data.setdefault(OPPORTUNITIES, {})[current] = dict(data[CARD_RECEIPTS][current][GUIDE])
        offer = data[OPPORTUNITIES][current]
        offer[DEMONSTRATION] = digest
        offer[MOVE_IDS] = [str(uuid4()) for _ in spec[STEPS]]
        return dict(eventId=current, completed=False)
    require(current == event and data.get(OPPORTUNITIES, {}).get(event, {}).get(DEMONSTRATION) == digest,
            rule_codes.STATE_CHANGED, "다시 시범을 확인하세요.")
    expected = data[OPPORTUNITIES][event].get(MOVE_IDS)
    require(expected and len(expected) == len(spec[STEPS]) and moves == expected, rule_codes.INVALID_STATE, "시범 순서와 다릅니다. 다시 연습하세요.")
    policy.lessons.complete(data, recipient, event, action, source)
    return dict(eventId=event, actionId=action, completed=True)
