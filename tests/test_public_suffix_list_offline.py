from __future__ import annotations

import tldextract
from tldextract import tldextract as tldextract_module

import utils


def test_presidio_domain_checks_use_the_bundled_public_suffix_list(monkeypatch):
    # Start from tldextract's default extractor, which downloads the list.
    monkeypatch.setattr(tldextract_module, "TLD_EXTRACTOR", tldextract_module.TLDExtract())

    utils._use_bundled_public_suffix_list()

    assert tldextract_module.TLD_EXTRACTOR.suffix_list_urls == ()
    # The conftest network guard fails this test if the list is downloaded.
    result = tldextract.extract("mail.example.co.uk")
    assert (result.domain, result.suffix) == ("example", "co.uk")
