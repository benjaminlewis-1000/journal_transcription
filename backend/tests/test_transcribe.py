from app.services.transcribe import MAX_BATCH_PAYLOAD_BYTES, PageInput, split_into_batches


def _page_with_size(tmp_path, name, size_bytes) -> PageInput:
    path = tmp_path / name
    path.write_bytes(b"\0" * size_bytes)
    return PageInput(page_id=name, image_path=str(path), languages=[])


def test_split_into_batches_keeps_small_pages_in_one_batch(tmp_path):
    pages = [_page_with_size(tmp_path, f"p{i}.jpg", 1024) for i in range(5)]
    batches = split_into_batches(pages, model="test")
    assert len(batches) == 1
    assert sum(len(b) for b in batches) == 5


def test_split_into_batches_splits_when_payload_would_exceed_the_cap(tmp_path):
    # Three pages at ~40% of the cap each (after base64 overhead): the
    # first two fit together under the 90%-headroom threshold (0.8), but
    # adding a third would push past it (1.2), so it starts a second batch.
    per_page = int(MAX_BATCH_PAYLOAD_BYTES * 0.40 / 1.33)
    pages = [_page_with_size(tmp_path, f"p{i}.jpg", per_page) for i in range(3)]
    batches = split_into_batches(pages, model="test")
    assert len(batches) == 2
    assert [len(b) for b in batches] == [2, 1]
    assert sum(len(b) for b in batches) == 3


def test_split_into_batches_preserves_all_pages_and_their_order(tmp_path):
    pages = [_page_with_size(tmp_path, f"p{i}.jpg", 2048) for i in range(10)]
    batches = split_into_batches(pages, model="test")
    flattened = [p for batch in batches for p in batch]
    assert [p.page_id for p in flattened] == [p.page_id for p in pages]


def test_split_into_batches_handles_a_single_oversized_page_alone(tmp_path):
    # A single page larger than the cap still gets its own batch rather than
    # being dropped or raising.
    oversized = _page_with_size(tmp_path, "huge.jpg", int(MAX_BATCH_PAYLOAD_BYTES * 0.95 / 1.33))
    small = _page_with_size(tmp_path, "small.jpg", 1024)
    batches = split_into_batches([oversized, small], model="test")
    assert len(batches) == 2
    assert batches[0] == [oversized]
