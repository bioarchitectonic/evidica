"""OA PDF retrieval with strict validation.

Route order reflects your learnings: Unpaywall (most reliable) -> Europe PMC
-> mark MANUAL_NEEDED for your library portal. We deliberately do NOT trust naive
PMC `/pdf/` direct URLs, and we validate every byte stream before saving.
"""
import requests

from .base import Stage
from ..models import PdfStatus
from ..config import PDF_DIR
from ..settings import email as get_email
from ..util import looks_like_pdf
from ..record_ids import identifiers_for, paper_id, pdf_file_key

UNPAYWALL = "https://api.unpaywall.org/v2"
EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"


class DownloadStage(Stage):
    name = "download"

    def run(self, *, triage=None, stream=None, limit=None) -> dict:
        targets = self.db.list(triage=triage, stream=stream,
                               pdf_status=PdfStatus.NONE.value, scope="active")
        if limit:
            targets = targets[:limit]
        ok = manual = failed = 0
        for row in targets:
            status, path, source = self.fetch_one(row)
            self.db.update(row["pmid"], pdf_status=status,
                          pdf_path=path, pdf_source=source)
            self.db.log(row["pmid"], self.name, f"{status} ({source})")
            ok += status == PdfStatus.DOWNLOADED.value
            manual += status == PdfStatus.MANUAL_NEEDED.value
            failed += status == PdfStatus.FAILED.value
        return {"attempted": len(targets), "downloaded": ok,
                "manual_needed": manual, "failed": failed}

    def fetch_one(self, row):
        """Resolve OA routes for one paper and download its PDF if found.

        Returns (pdf_status, pdf_path, pdf_source). Public because the web layer
        calls it for single + background downloads, not just the CLI batch run.
        """
        local_id = paper_id(row)
        identifiers = identifiers_for(self.db, row)
        pmid, pmcid = identifiers.get("pmid"), identifiers.get("pmcid")
        doi = identifiers.get("doi") or row.get("doi")
        for source, url in (("unpaywall", self._unpaywall_url(doi)),
                            ("europepmc", self._europepmc_url(pmid, pmcid))):
            if not url:
                continue
            content = self._download(url)
            if content and looks_like_pdf(content):
                dest = PDF_DIR / f"{pdf_file_key(local_id)}.pdf"
                PDF_DIR.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
                return PdfStatus.DOWNLOADED.value, str(dest), source
        # OA exhausted -> a human grabs it from the institution's library portal
        return PdfStatus.MANUAL_NEEDED.value, None, "library_portal"

    def _unpaywall_url(self, doi):
        if not doi:
            return None
        try:
            r = requests.get(f"{UNPAYWALL}/{doi}",
                            params={"email": get_email()}, timeout=30)
            if r.status_code != 200:
                return None
            loc = (r.json() or {}).get("best_oa_location") or {}
            return loc.get("url_for_pdf")
        except requests.RequestException:
            return None

    def _europepmc_url(self, pmid=None, pmcid=None):
        if pmcid:
            return f"{EUROPEPMC}/PMC/{str(pmcid).upper()}/fullTextPDF"
        if not pmid:
            return None
        try:
            r = requests.get(f"{EUROPEPMC}/search",
                            params={"query": f"EXT_ID:{pmid} AND SRC:MED",
                                    "format": "json", "resultType": "core"},
                            timeout=30)
            if r.status_code != 200:
                return None
            res = r.json().get("resultList", {}).get("result", [])
            if not res or not res[0].get("pmcid"):
                return None
            pmcid = res[0]["pmcid"]
            return f"{EUROPEPMC}/PMC/{pmcid}/fullTextPDF"
        except requests.RequestException:
            return None

    def _download(self, url):
        try:
            r = requests.get(url, timeout=60, allow_redirects=True,
                            headers={"User-Agent":
                                     f"Evidica/0.1 (mailto:{get_email()})"})
            return r.content if r.status_code == 200 else None
        except requests.RequestException:
            return None
