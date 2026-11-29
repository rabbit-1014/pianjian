"""Readable display metadata over an already validated source proof."""


def source_title(proof):
    collection = (proof.get('collection_title') or '').strip()
    part = (proof.get('part_title') or '').strip()
    if collection and part and collection != part:
        return f"{collection} · P{proof['page']} {part}"
    return collection or part or proof['bvid']
