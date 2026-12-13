"""Read a trusted company's public catalog independently of the product index."""

from collections import deque
from dataclasses import asdict, dataclass, field, replace
from json import dumps
from typing import Literal, Mapping, Protocol

Cursor = int | str | None
AttachmentStatus = Literal['available', 'empty', 'missing', 'invalid']
VersionStatus = Literal['current', 'historical', 'unknown']


@dataclass(frozen=True)
class CatalogSource:
    url: str
    snapshot: str | None = None
    snapshot_kind: str = 'api_response'
    text: str | None = None


@dataclass(frozen=True)
class RowRef:
    catalog_key: str
    row_key: str
    version_key: str

    def identity_key(self) -> str:
        return dumps([self.catalog_key, self.row_key, self.version_key], ensure_ascii=False, separators=(',', ':'))


@dataclass(frozen=True)
class AttachmentRef:
    row: RowRef
    field: str
    item_key: str


@dataclass(frozen=True)
class Attachment:
    field: str
    item_key: str
    kind: str
    status: AttachmentStatus
    raw: object = None
    url: str | None = None
    source_category: str | None = None

    def ref_for(self, row: RowRef) -> AttachmentRef:
        return AttachmentRef(row, self.field, self.item_key)


@dataclass(frozen=True)
class CatalogRow:
    ref: RowRef
    name: str
    source: CatalogSource
    attachments: tuple[Attachment, ...] = ()
    version_status: VersionStatus = 'unknown'
    version_evidence: Mapping[str, object] | None = None
    parent: RowRef | None = None
    row_index: int | None = None
    raw: Mapping[str, object] | None = None
    receipt_key: str | None = None  # Stable key already used in persisted task proofs.
    # A current material row can share the identity of its explicitly linked product row.
    identity_role: Literal['product', 'navigation', 'material'] = 'product'
    equivalence_key: str | None = None  # Adapter-attested identity, never a content hash.
    sales_status: str | None = None

    def _content(self):
        # All fields that identify or describe the disclosure, excluding its page location.
        return (self.name, self.attachments, self.version_status, self.version_evidence, self.parent,
                self.identity_role, self.equivalence_key, self.sales_status)


@dataclass(frozen=True)
class CatalogEntry:
    key: str
    label: str
    url: str
    first_cursor: Cursor = None
    supports_keyword: bool = False
    sales_status: str | None = None
    sequential_pages: bool = True
    params: Mapping[str, object] = field(default_factory=dict)
    scoped: bool = False
    missing_is_failure: bool = True
    parent_history: bool = False  # The adapter attests that this entry contains only the linked parent's history.


@dataclass(frozen=True)
class ChildCatalogRef:
    entry: CatalogEntry
    parent: RowRef


@dataclass(frozen=True)
class CatalogQuery:
    entry: CatalogEntry
    cursor: Cursor = None
    page_size: int = 100
    keyword: str = ''
    parent: RowRef | None = None


@dataclass(frozen=True)
class CatalogFailure:
    code: str
    message: str
    entry_key: str | None = None
    cursor: Cursor = None
    url: str | None = None
    parent: RowRef | None = None
    details: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class CatalogPage:
    source: CatalogSource
    rows: tuple[CatalogRow, ...] = ()
    child_queries: tuple[ChildCatalogRef, ...] = ()
    next_cursor: Cursor = None
    reported_total: int | None = None
    reported_pages: int | None = None
    failures: tuple[CatalogFailure, ...] = ()
    observed_count: int | None = None
    observed_cursor: Cursor = None
    keyword_mode: Literal['none', 'server', 'local'] = 'none'
    requested_url: str | None = None
    content_type: str | None = None
    scoped_candidates: tuple[dict, ...] = ()
    source_pages: tuple[str, ...] = ()


class CatalogAdapter(Protocol):
    def list_catalogs(self) -> tuple[CatalogEntry, ...]: ...

    async def read_page(self, query: CatalogQuery) -> CatalogPage: ...


@dataclass(frozen=True)
class CatalogCoverage:
    entry: CatalogEntry
    parent: RowRef | None
    pages: tuple[tuple[CatalogQuery, CatalogPage], ...]
    failures: tuple[CatalogFailure, ...]
    observed_rows: int
    reported_total: int | None
    reported_pages: int | None
    terminal: bool

    @property
    def complete(self) -> bool:
        return self.terminal and not self.failures


@dataclass(frozen=True)
class CatalogResult:
    coverage: tuple[CatalogCoverage, ...]
    rows: tuple[CatalogRow, ...]
    full_scope: bool

    @property
    def failures(self) -> tuple[CatalogFailure, ...]:
        return tuple(failure for entry in self.coverage for failure in entry.failures)

    @property
    def complete(self) -> bool:
        return self.full_scope and bool(self.coverage) and all(entry.complete for entry in self.coverage)


def _failure(query, source, code, message, **details):
    return CatalogFailure(code, message, query.entry.key, query.cursor, source.url, query.parent, details)


def _cursor_failure(query, page, seen):
    if page.observed_cursor is not None and page.observed_cursor != query.cursor:
        return _failure(query, page.source, 'unexpected_page', '官网返回的游标与请求不一致',
                        actualCursor=page.observed_cursor)
    next_cursor = page.next_cursor
    if next_cursor is None:
        return None
    if next_cursor in seen or next_cursor == query.cursor:
        return _failure(query, page.source, 'cursor_not_advanced', '官网续页游标已访问', nextCursor=next_cursor)
    if query.entry.sequential_pages and type(query.cursor) is int and next_cursor != query.cursor + 1:
        return _failure(query, page.source, 'cursor_jump', '官网续页页码不连续', nextCursor=next_cursor)
    return None


def _terminal_count_failure(query, page, observed, page_count, totals, counts):
    if ((totals and observed not in totals)
            or (counts and page_count not in counts
                and not (counts == {0} and page_count == 1 and observed == 0))):
        return _failure(query, page.source, 'terminal_count_mismatch', '遍历结果与官网报告的总量不一致',
                        observedRows=observed, observedPages=page_count,
                        reportedTotals=sorted(totals), reportedPages=sorted(counts))
    return None


class CatalogReader:
    """One reader per task. Cached pages can be reread with refresh=True or clear_cache()."""

    def __init__(self, adapter: CatalogAdapter):
        self.adapter = adapter
        self._pages: dict[str, CatalogPage] = {}

    def clear_cache(self) -> None:
        self._pages.clear()

    async def read_page(self, query: CatalogQuery, *, refresh: bool = False) -> CatalogPage:
        if query.cursor is None and query.entry.first_cursor is not None:
            query = replace(query, cursor=query.entry.first_cursor)
        local = bool(query.keyword) and not query.entry.supports_keyword
        request = replace(query, keyword='') if local else query
        key = dumps(asdict(request), ensure_ascii=False, sort_keys=True)
        if refresh or key not in self._pages:
            try:
                page = await self.adapter.read_page(request)
            except Exception as error:
                page = CatalogPage(CatalogSource(query.entry.url),
                                   failures=(CatalogFailure('request_error', str(error)),))
            if not page.failures:
                self._pages[key] = page
            elif refresh:
                self._pages.pop(key, None)
        else:
            page = self._pages[key]
        failures = tuple(replace(failure, entry_key=query.entry.key, cursor=query.cursor, parent=query.parent,
                                 url=failure.url or page.source.url) for failure in page.failures)
        size = page.observed_count if page.observed_count is not None else len(page.rows)
        # Validate the source counts before local keyword filtering changes the visible rows.
        # A first terminal page is a whole directory; later pages need walk's aggregate counts.
        if not failures and page.next_cursor is None and (
                query.cursor == query.entry.first_cursor or (size == 0 and (page.reported_total or 0) > 0)):
            failure = _terminal_count_failure(
                query, page, size, 1,
                {page.reported_total} if page.reported_total is not None else set(),
                {page.reported_pages} if page.reported_pages is not None else set())
            if failure:
                failures += (failure,)
        if local:
            parent_refs = {row.ref for row in page.rows if query.keyword in row.name}
            return replace(page, rows=tuple(row for row in page.rows if row.ref in parent_refs),
                           child_queries=tuple(child for child in page.child_queries if child.parent in parent_refs),
                           failures=failures, keyword_mode='local',
                           observed_count=page.observed_count if page.observed_count is not None else len(page.rows))
        return replace(page, failures=failures, keyword_mode='server' if query.keyword else 'none')

    async def walk(self, *, entry_keys: set[str] | None = None, page_size: int = 100,
                   keyword: str = '', page_limit: int | None = None) -> CatalogResult:
        """Walk root and linked directories. page_limit bounds attempted pages across the walk."""
        if page_limit is not None and page_limit < 0:
            raise ValueError('page_limit must be non-negative')
        roots = self.adapter.list_catalogs()
        if entry_keys is not None and entry_keys - {entry.key for entry in roots}:
            raise ValueError('unknown catalog entry key')
        selected = tuple(entry for entry in roots if entry_keys is None or entry.key in entry_keys)
        queue = deque((entry, None) for entry in selected)
        scheduled = {(entry.key, None): entry for entry in selected}
        rows_by_ref: dict[RowRef, list[CatalogRow]] = {}
        rows, coverage = [], []
        remaining = page_limit
        while queue:
            entry, parent = queue.popleft()
            pages, failures = [], []
            cursor, seen, terminal = entry.first_cursor, set(), False
            page_rows, seen_rows = set(), set()
            totals, counts = set(), set()
            observed = 0
            while remaining != 0:
                if remaining is not None:
                    remaining -= 1
                query = CatalogQuery(entry, cursor, page_size, keyword if parent is None else '', parent)
                page = await self.read_page(query)
                pages.append((query, page))
                failures.extend(page.failures)
                seen.add(cursor)
                size = page.observed_count if page.observed_count is not None else len(page.rows)
                observed += size
                if page.reported_total is not None:
                    totals.add(page.reported_total)
                if page.reported_pages is not None:
                    counts.add(page.reported_pages)
                row_versions = []
                for row in page.rows:
                    previous = rows_by_ref.setdefault(row.ref, [])
                    index = next((i for i, item in enumerate(previous) if item._content() == row._content()), None)
                    if index is None:
                        if previous:
                            failures.append(_failure(query, page.source, 'row_identity_conflict',
                                                     '同一官网行版本返回不同内容', rowKey=row.ref.identity_key()))
                        index = len(previous)
                        previous.append(row)
                        rows.append(row)
                    row_versions.append((row.ref, index))
                # Equivalent partial overlaps are observations of the same disclosure.
                # Whole repeated pages and duplicates within a page remain failures.
                signature = frozenset(row_versions)
                repeated = bool(signature) and signature in page_rows
                if repeated:
                    failures.append(_failure(query, page.source, 'repeated_page', '官网重复返回相同的目录行'))
                elif len(signature) != len(row_versions) or (signature and signature <= seen_rows):
                    failures.append(_failure(query, page.source, 'repeated_row', '官网目录页面行重复且无法证明新增覆盖'))
                page_rows.add(signature)
                seen_rows.update(signature)
                for child in page.child_queries:
                    key = child.entry.key, child.parent
                    if key not in scheduled:
                        scheduled[key] = child.entry
                        queue.append((child.entry, child.parent))
                    elif scheduled[key] != child.entry:
                        failures.append(_failure(query, page.source, 'child_catalog_conflict', '子目录引用的查询参数发生变化',
                                                 childKey=child.entry.key))
                pagination_errors = len(totals) > 1 or len(counts) > 1
                if pagination_errors:
                    failures.append(_failure(query, page.source, 'pagination_mismatch', '官网报告的目录总量发生变化',
                                             reportedTotals=sorted(totals), reportedPages=sorted(counts)))
                cursor_failure = _cursor_failure(query, page, seen)
                if cursor_failure:
                    failures.append(cursor_failure)
                if not page.failures and size == 0 and page.next_cursor is not None:
                    failures.append(_failure(query, page.source, 'empty_continued_page', '官网返回空页但仍有续页'))
                if pagination_errors or cursor_failure or repeated:
                    break
                if page.next_cursor is None:
                    terminal = not page.failures
                    if terminal:
                        failure = _terminal_count_failure(query, page, observed, len(pages), totals, counts)
                        if failure:
                            failures.append(failure)
                    break
                cursor = page.next_cursor
            coverage.append(CatalogCoverage(entry, parent, tuple(pages), tuple(failures), observed,
                                           min(totals) if len(totals) == 1 else None,
                                           min(counts) if len(counts) == 1 else None, terminal))
        return CatalogResult(tuple(coverage), tuple(rows), len(selected) == len(roots) and not keyword and not any(entry.scoped for entry in selected))
