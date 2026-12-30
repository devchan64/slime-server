"""승계 미리보기에서 원천 개체의 사용 근거, 보류 여부와 조합 한도를 판정한다."""
MAX_GRAMS = 3000
MAX_ITEMS = 3
STARTER = "starter-"
WEIGHT = "weightG"
ITEM = "instanceId"
BUNDLE_FIELDS = ("parts", "contents")
REVIEW = "needs_review"
DEFINITION = "definitionId"
USED = "used_items"
CANDIDATE = "candidate"
HOLD = "review"
SURVEY = "survey_id"
BATTLE = "battle_id"
COMPLETED = "completed_at"


def usage_order(row):
    return row[COMPLETED], row.get(BATTLE, ""), row.get(SURVEY, "")


def compare(equipment, records, catalog, selected):
    """보류품은 선택 가능 무게에 합산하지 않는다. 승계 한도와 가방 수용량은 별도 판정한다."""
    uses = {}
    for record in records:
        for item in record[USED]:
            if not record[REVIEW]:
                uses[item[ITEM]] = (item[DEFINITION], record)
    candidates = []
    for row in equipment:
        iid = row["id"]
        spec = row["definition_snapshot"]
        if (iid not in uses or row["origin_contract_id"].startswith(STARTER)
                or any(spec.get(field) for field in BUNDLE_FIELDS)):
            continue
        definition, record = uses[iid]
        source = dict(surveyId=record[SURVEY]) if SURVEY in record else dict(battleId=record[BATTLE])
        weight = spec.get(WEIGHT)
        valid_weight = type(weight) is int and weight > 0
        current = catalog.get(definition)
        review = (not valid_weight or not current or current.get("version") != row["definition_version"]
                  or definition != row["definition_id"] or row["reservation_id"] is not None)
        candidates.append(dict(instanceId=iid, definitionId=definition, **source, completedAt=record[COMPLETED],
                               nameTranslations=dict(ko=spec.get("name",definition), en=spec.get("englishName",definition)),
                               weightG=weight if valid_weight else None, status=HOLD if review else CANDIDATE,
                               currentDurability=row["current_durability"], maxDurability=row["max_durability"]))
    return selection(candidates, any(row[REVIEW] for row in records), selected)


def selection(candidates, review, selected):
    """이미 고정된 후보는 현재 장비 목록이나 새 카탈로그로 다시 계산하지 않는다."""
    allowed = {item[ITEM]: item[WEIGHT] for item in candidates if item["status"] == CANDIDATE}
    if len(selected) != len(set(selected)) or any(iid not in allowed for iid in selected):
        raise ValueError("중복되거나 승계할 수 없는 장비입니다.")
    grams = sum(allowed[iid] for iid in selected)
    return dict(candidates=candidates, usageUnderReview=review,
                maxWeightG=MAX_GRAMS, maxItems=MAX_ITEMS, selectedWeightG=grams,
                excessWeightG=max(0, grams-MAX_GRAMS), excessItems=max(0, len(selected)-MAX_ITEMS))
