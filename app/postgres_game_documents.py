"""도시 입장 서류를 조회 시각 기준으로 표시한다. 실제 입장 권한은 이동 시 재검사한다."""

PERMIT_ITEM = "city-traveler-permit"
PERMIT_SECONDS = 7 * 24 * 60 * 60
CITIZENSHIP_SOURCES = {"initial", "purchase"}
PENDING, VALID, EXPIRED = "PENDING", "VALID", "EXPIRED"


def city_name(fields, city):
    return fields.get(city, {}).get("worldV2", {}).get("nameTranslations", {}).get("ko") or city


def document_status(start, end, now):
    if now < start:
        return PENDING
    return VALID if now < end else EXPIRED


def citizenship_summary(player, fields, now):
    records = []
    for row in player["data"].get("citizenships", []):
        if row.get("playerId") != player["id"] or row.get("source") not in CITIZENSHIP_SOURCES:
            continue
        city = row["cityId"]
        start, end = row["startsAt"], row["expiresAt"]
        records.append(dict(cityId=city, cityName=city_name(fields, city), source=row["source"],
                            startsAt=start, expiresAt=end, status=document_status(start, end, now)))
    return {"records": records}


def permit_summary(player, fields, now):
    records = []
    permits = player["data"].get("travelerPermits", [])
    if not permits:
        return {"records": records}
    # 예전 발급 기록은 이름 없이 보존하고 도시가 다른 동명 ID는 사용하지 않는다.
    issuers = {
        (guard["cityId"], guard["id"]): guard["name"]
        for field in fields.values()
        for guard in field.get("view", {}).get("guardCenters", [])
        if guard.get("name")
    }
    seen = set()
    for row in permits:
        if row.get("playerId") != player["id"] or row.get("itemId") != PERMIT_ITEM:
            continue
        identifier = row["instanceId"]
        city = row["cityId"]
        start, end = row["issuedAt"], row["expiresAt"]
        if identifier in seen or end != start + PERMIT_SECONDS:
            continue
        seen.add(identifier)
        record = dict(instanceId=identifier, itemId=PERMIT_ITEM, playerId=player["id"],
                      cityId=city, cityName=city_name(fields, city), issuerId=row["issuerId"],
                      issuedAt=start, expiresAt=end, status=document_status(start, end, now),
                      nameTranslations=dict(ko="여행자증명서", en="Traveler Certificate"),
                      quantity=1, weightG=None)
        issuer_name = issuers.get((city, row["issuerId"]))
        if issuer_name:
            record["issuerName"] = issuer_name
        records.append(record)
    return {"records": records}
