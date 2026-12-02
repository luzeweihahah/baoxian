from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from lzma import LZMAError
from pathlib import PurePosixPath, PureWindowsPath
import stat
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from pypdf import PdfReader
from pypdf.errors import PyPdfError


MAX_ARCHIVE_ENTRIES = 64
MAX_EXPANDED_BYTES = 128 * 1024 * 1024
ZIP_SIGNATURES = (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')


@dataclass(frozen=True)
class PdfMember:
    index: int
    name: str
    body: bytes
    pages: int

    @property
    def sha256(self):
        return sha256(self.body).hexdigest()

    def metadata(self):
        return {'entryIndex': self.index, 'name': self.name, 'sha256': self.sha256,
                'sizeBytes': len(self.body), 'pages': self.pages}


def _safe_name(name):
    path = PurePosixPath(name)
    return (name and not path.is_absolute() and not PureWindowsPath(name).drive
            and '..' not in path.parts and '\\' not in name and ':' not in name
            and not any(ord(char) < 32 for char in name) and bool(path.parts))


def read_pdf_members(body, member_limit):
    """Read PDF members directly from a bounded ZIP stream, without extracting paths."""
    try:
        with ZipFile(BytesIO(body)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARCHIVE_ENTRIES or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
                return (), [{'reason': 'archive_too_large'}]
            names = [entry.orig_filename for entry in entries]
            if (not all(map(_safe_name, names))
                    or len({str(PurePosixPath(name)).casefold() for name in names}) != len(names)):
                return (), [{'reason': 'unsafe_archive_paths'}]
            members, issues, expanded = [], [], 0
            for index, entry in enumerate(entries):
                context = {'entryIndex': index, 'name': entry.orig_filename}
                if stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1:
                    issues.append({**context, 'reason': 'unsupported_archive_member'})
                    continue
                if entry.is_dir() and entry.file_size == 0:
                    continue
                if PurePosixPath(entry.filename).suffix.lower() != '.pdf':
                    issues.append({**context, 'reason': 'unsupported_archive_member'})
                    continue
                limit = min(member_limit, MAX_EXPANDED_BYTES - expanded)
                if entry.file_size > limit:
                    issues.append({**context, 'reason': 'archive_member_too_large', 'maxBytes': limit})
                    continue
                try:
                    with archive.open(entry) as stream:
                        content = stream.read(limit + 1)
                    expanded += len(content)
                    if len(content) > limit:
                        issues.append({**context, 'reason': 'archive_member_too_large', 'maxBytes': limit})
                        continue
                    if len(content) != entry.file_size or not content.startswith(b'%PDF-'):
                        raise ValueError('invalid_pdf_member')
                    pdf = PdfReader(BytesIO(content))
                    pages = 0 if pdf.is_encrypted else len(pdf.pages)
                    if not pages:
                        raise ValueError('empty_pdf_member')
                except (BadZipFile, PyPdfError, RuntimeError, NotImplementedError, ValueError, OSError, EOFError,
                        LZMAError, ZlibError):
                    issues.append({**context, 'reason': 'unreadable_archive_member'})
                    continue
                members.append(PdfMember(index, entry.orig_filename, content, pages))
            if not members and not issues:
                issues.append({'reason': 'archive_without_pdf'})
            return tuple(members), issues
    except (BadZipFile, ValueError, OSError, EOFError):
        return (), [{'reason': 'invalid_zip'}]


def single_pdf_member(body, member_limit):
    members, issues = read_pdf_members(body, member_limit)
    return members[0] if len(members) == 1 and not issues else None
