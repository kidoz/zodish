"""Accept both old and new JSON field names, then write only the new one."""

from dataclasses import dataclass
from datetime import date
from typing import Annotated, assert_type

from zodish import Failure, z


@dataclass(frozen=True)
class Shipment:
    ship_date: Annotated[date, z.codecs.iso_date().wire_names(("shipDate", "date"))]


shipment = z.codecs.dataclass(Shipment)
legacy = b'{"date":"2027-01-02"}'
current = b'{"shipDate":"2027-01-02"}'
order = assert_type(shipment.parse_json(legacy, max_bytes=256), Shipment)
assert order.ship_date == date(2027, 1, 2)
assert shipment.parse_json(current, max_bytes=256) == order
assert shipment.encode(order) == {"shipDate": "2027-01-02"}

conflict = shipment.safe_parse_json(
    b'{"date":"2027-01-02","shipDate":"2027-01-03"}', max_bytes=256,
)
assert isinstance(conflict, Failure)
assert conflict.error.issues[0].code == "duplicate_key"
