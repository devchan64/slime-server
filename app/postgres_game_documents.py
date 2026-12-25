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
    seen = set()
    for row in player["data"].get("travelerPermits", []):
        if row.get("playerId") != player["id"] or row.get("itemId") != PERMIT_ITEM:
            continue
        identifier = row["instanceId"]
        city = row["cityId"]
        start, end = row["issuedAt"], row["expiresAt"]
        if identifier in seen or end != start + PERMIT_SECONDS:
            continue
        seen.add(identifier)
        records.append(dict(instanceId=identifier, itemId=PERMIT_ITEM, playerId=player["id"],
                            cityId=city, cityName=city_name(fields, city), issuerId=row["issuerId"],
                            issuedAt=start, expiresAt=end, status=document_status(start, end, now),
                            nameTranslations=dict(ko="여행자증명서", en="Traveler Certificate"),
                            quantity=1, weightG=None))
    return {"records": records}
