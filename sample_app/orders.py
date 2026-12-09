def totals(order_ids, db):
    return {oid: db.get_total(oid) for oid in order_ids}
