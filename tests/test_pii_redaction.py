import re
import time
import uuid
from types import SimpleNamespace

import pytest
import regex as re_module

from ai_functions import anonymize_prompt
from pii_recognizers import analyze_private_text, get_aggressive_entities
from utils import build_presidio_analyzer
import utils as utils_module


def _configure_tld_cache(monkeypatch, tmp_path) -> None:
    cache_dir = tmp_path / f"tldextract-{uuid.uuid4().hex}"
    monkeypatch.setenv("TLDEXTRACT_CACHE", str(cache_dir))
    monkeypatch.setenv("TLDEXTRACT_CACHE_TIMEOUT", "1")


def test_build_presidio_analyzer_detects_ssn_like_values(monkeypatch, tmp_path):
    _configure_tld_cache(monkeypatch, tmp_path)

    analyzer = build_presidio_analyzer()
    text = "My SSN is 123-45-6789."

    results = analyzer.analyze(
        text=text,
        entities=["US_SSN"],
        language="en",
        score_threshold=0,
    )

    assert any(result.entity_type == "US_SSN" and text[result.start : result.end] == "123-45-6789" for result in results)


def test_build_presidio_analyzer_disables_public_suffix_network_fetches(monkeypatch, tmp_path):
    import tldextract

    _configure_tld_cache(monkeypatch, tmp_path)
    build_presidio_analyzer()

    assert tldextract.extract.suffix_list_urls == ()
    assert tldextract.extract("user@example.com").fqdn == "example.com"


def test_anonymize_prompt_defaults_focus_on_high_confidence_identifiers(monkeypatch, tmp_path):
    _configure_tld_cache(monkeypatch, tmp_path)

    prompt = "Email me at alex@example.com, call me at 415-555-1234, and note my SSN is 123-45-6789."
    result = anonymize_prompt(prompt)

    assert result["clean_prompt"] == (
        "Email me at <EMAIL_ADDRESS_1>, call me at <PHONE_NUMBER_1>, "
        "and note my SSN is <US_SSN_1>."
    )
    assert result["pii_parameters"] == {
        "<EMAIL_ADDRESS_1>": "alex@example.com",
        "<PHONE_NUMBER_1>": "415-555-1234",
        "<US_SSN_1>": "123-45-6789",
    }


def test_image_redaction_runtime_is_cached(monkeypatch):
    build_calls = []

    def fake_build_runtime():
        build_calls.append("built")
        return {
            "redactor": object(),
            "custom_recognizer_count": 3,
            "init_elapsed_ms": 17,
        }

    utils_module._reset_image_redaction_runtime_cache_for_tests()
    monkeypatch.setattr(utils_module, "_build_image_redaction_runtime", fake_build_runtime)

    runtime_first, cache_hit_first = utils_module._get_image_redaction_runtime()
    runtime_second, cache_hit_second = utils_module._get_image_redaction_runtime()

    assert runtime_first is runtime_second
    assert cache_hit_first is False
    assert cache_hit_second is True
    assert build_calls == ["built"]

    utils_module._reset_image_redaction_runtime_cache_for_tests()


def test_text_pictures_and_pdfs_share_one_analyzer(monkeypatch):
    import ai_functions

    analyzer = object()
    monkeypatch.setattr(utils_module, "build_presidio_analyzer", lambda: analyzer)

    assert utils_module._build_image_redaction_runtime()["redactor"]._analyzer is analyzer
    assert ai_functions.get_analyzer() is analyzer


def test_scrub_file_metadata_with_exiftool_invokes_expected_command(monkeypatch):
    run_calls = []

    class FakeCompletedProcess:
        returncode = 0
        stdout = "1 image files updated"
        stderr = ""

    def fake_run(args, stdout=None, stderr=None, text=None, check=None):
        run_calls.append(args)
        assert args[:3] == ["exiftool", "-overwrite_original", "-all="]
        assert args[3].endswith(".png")
        with open(args[3], "rb") as fh:
            assert fh.read() == b"original-image-bytes"
        with open(args[3], "wb") as fh:
            fh.write(b"scrubbed-image-bytes")
        return FakeCompletedProcess()

    monkeypatch.setattr(utils_module.shutil, "which", lambda name: "/usr/bin/exiftool")
    monkeypatch.setattr(utils_module.subprocess, "run", fake_run)

    scrubbed = utils_module.scrub_file_metadata_with_exiftool(
        b"original-image-bytes",
        media_type="image/png",
    )

    assert scrubbed == b"scrubbed-image-bytes"
    assert len(run_calls) == 1


def test_scrub_file_metadata_with_exiftool_raises_on_subprocess_failure(monkeypatch):
    class FakeCompletedProcess:
        returncode = 1
        stdout = ""
        stderr = "fatal exiftool error"

    monkeypatch.setattr(utils_module.shutil, "which", lambda name: "/usr/bin/exiftool")
    monkeypatch.setattr(utils_module.subprocess, "run", lambda *args, **kwargs: FakeCompletedProcess())

    with pytest.raises(utils_module.MetadataScrubError, match="fatal exiftool error"):
        utils_module.scrub_file_metadata_with_exiftool(
            b"broken-image-bytes",
            media_type="image/png",
        )


@pytest.mark.parametrize(("entity", "value", "prefix", "suffix"), [
    ("EMAIL_ADDRESS", "desk＠exam\u200bple.org", "メール：", "です。"),
    ("EMAIL_ADDRESS", "ｈｅｌｐ@example.net", "📬 ", "!"),
    ("PHONE_NUMBER", "０８０-２２２２-３３３３", "電話 ", "。"),
    ("PERSON", "小川百合", "お名前は", "です。"),
    ("PERSON", "André Morel", "Je m'appelle ", "."),
    ("DATE", "٢٨ يناير ١٩٨٠", "تاريخ ", "،"),
    ("DATE", "13 de febrero de 1975", "Fecha: ", "."),
    ("ADDRESS", "Postplatz 18", "Anschrift: ", "."),
    ("ADDRESS", "99 rue du Lac", "Domicile: ", "!"),
    ("ADDRESS", "01234", "ZIP code: ", "."),
    ("RECEIPT_NUMBER", "NN982742", "Ticket ", "."),
])
def test_multilingual_spans_round_trip(entity, value, prefix, suffix):
    from utils import multireplace

    text = prefix + value + suffix
    result = anonymize_prompt(text, entities=[entity])
    assert value not in result["clean_prompt"]
    assert multireplace(result["clean_prompt"], result["pii_parameters"]) == text


def test_literal_placeholder_and_repeated_email_preserve_exact_source():
    from utils import multireplace

    text = "Replace <EMAIL_ADDRESS_1> with qa@example.com or qa@example.com."
    result = anonymize_prompt(text, entities=["EMAIL_ADDRESS"])
    assert result["pii_parameters"] == {"<EMAIL_ADDRESS_2>": "qa@example.com"}
    assert result["clean_prompt"].count("<EMAIL_ADDRESS_2>") == 2
    assert multireplace(result["clean_prompt"], result["pii_parameters"]) == text


def test_ordinary_words_and_counts_are_not_receipts_or_postal_addresses():
    text = "The workstation completed 47862 operations."
    assert anonymize_prompt(text, entities=["RECEIPT_NUMBER", "ADDRESS"])["clean_prompt"] == text


def test_overlapping_detections_cannot_leave_visible_suffix():
    from types import SimpleNamespace
    from utils import analyze_line

    def analyze(**options):
        return [
            SimpleNamespace(start=0, end=6, score=1.0, entity_type="PERSON"),
            SimpleNamespace(start=2, end=11, score=0.8, entity_type="EMAIL_ADDRESS"),
        ]

    results = analyze_line(SimpleNamespace(analyze=analyze), "qa@test.org", ["PERSON", "EMAIL_ADDRESS"], 0.4)
    assert [r.text for r in results] == ["qa@test.org"]


def test_missing_custom_recognizers_abort_initialization(monkeypatch):
    import pii_recognizers

    def unavailable(*args):
        raise RuntimeError("Recognizers unavailable")

    monkeypatch.setattr(pii_recognizers, "add_custom_recognizers_to_analyzer", unavailable)
    with pytest.raises(RuntimeError, match="Recognizers unavailable"):
        build_presidio_analyzer()


def _visible_part(text: str, value: str, entities: list[str] | None = None) -> str:
    """Letters and digits of the value that a model provider would still receive."""
    result = anonymize_prompt(text, entities or get_aggressive_entities())
    start, position, visible = text.index(value), 0, ""
    for part in re.split(r"(<[A-Z0-9_]+_\d+>)", result["clean_prompt"]):
        original = result["pii_parameters"].get(part, part)
        if part not in result["pii_parameters"]:
            visible += part[max(0, start - position):max(0, start + len(value) - position)]
        position += len(original)
    assert position == len(text)
    return "".join(filter(str.isalnum, visible))


@pytest.mark.parametrize(("text", "value"), [
    # Card, account and ID numbers in ordinary formatting
    ("Pay with 2221-0000-0000-0009 today", "2221-0000-0000-0009"),
    ("カード番号は4111111111111111です", "4111111111111111"),
    ("我的手机号是13812345678，请回电", "13812345678"),
    ("服务器192.0.2.44无法访问", "192.0.2.44"),
    ("SSN 219\u201109\u20119999 on file", "219\u201109\u20119999"),
    ("SSN: _219-09-9999_", "219-09-9999"),
    ("SSN 219&#45;09&#45;9999 on file", "219&#45;09&#45;9999"),
    ("the card 4111 1111\n1111 1111 was declined", "4111 1111\n1111 1111"),
    ("Seen from 2001:db8:85a3::8a2e:370:7334 today", "2001:db8:85a3::8a2e:370:7334"),
    ("NI number QQ 12 34 56 C".replace("QQ", "AB"), "AB 12 34 56 C"),
    ("Sort code 12-34-56, account 12345678", "12-34-56"),
    ("MAC 00:1A:2B:3C:4D:5E joined", "00:1A:2B:3C:4D:5E"),
    ("CPF 529.982.247-25 do cliente", "529.982.247-25"),
    ("My Aadhaar is 2345 6789 0124", "2345 6789 0124"),
    ("Kennzeichen B-AB 1234 gesehen", "B-AB 1234"),
    ("write to ann [at] example [dot] com", "ann [at] example [dot] com"),
    ("ping me at ann_lee92 on discord: @ann.lee92", "ann.lee92"),
    # Names, addresses and dates that the English model misses or cuts short
    ("Me llamo Lucía Fernández y vivo en Calle Mayor 12, 28013 Madrid.", "Lucía Fernández"),
    ("Me llamo Lucía Fernández y vivo en Calle Mayor 12, 28013 Madrid.", "Calle Mayor 12, 28013 Madrid"),
    ("Sehr geehrte Frau Zimmermann, Ihre Rechnung ist fällig.", "Zimmermann"),
    ("고객 김민수님이 전화했습니다", "김민수"),
    ("Send it to 12 Church Lane, Leeds LS6 2AB please", "12 Church Lane, Leeds LS6 2AB"),
    ("DOB 14.03.1986, room 4", "14.03.1986"),
])
def test_private_values_are_hidden_completely_in_everyday_formats(text, value):
    assert _visible_part(text, value) == ""


# Built from pieces so that no scanner takes these made-up values for leaked ones.
_KEY = "aB3dE6gH9jK2" * 4


@pytest.mark.parametrize("entities", [None, ["PERSON", "SECRET"]])
@pytest.mark.parametrize("secret", [
    "sk-" + "proj-" + _KEY,
    "ghp_" + _KEY[:36],
    "AKIA" + "Q3EXAMPLE7TESTK2",
    "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0In0." + _KEY[:43],
    "-----BEGIN RSA " + "PRIVATE KEY-----\n" + "\n".join([_KEY] * 3) + "\n-----END RSA " + "PRIVATE KEY-----",
])
def test_credentials_are_hidden_by_default(secret, entities):
    assert _visible_part(f"This fails:\n{secret}\nWhat is wrong?", secret, entities) == ""


@pytest.mark.parametrize(("text", "value"), [
    ("the report job fails: mysql://etl_runner:Quartz-77x@10.3.0.8/stats", "etl_runner"),
    ("sshd[811]: Accepted publickey for build-karin from 198.51.100.7 port 50122 ssh2", "build-karin"),
    ("the router lists \"Katinka's-iPad\", whose is it", "Katinka"),
    ("my sister turns 30 on the 9th of June, any ideas", "9th of June"),
    ("su cumpleaños es el 4 de abril", "4 de abril"),
    ("please answer the court in case no. 2025/CV/0417 for me", "2025/CV/0417"),
    ("INSERT INTO users VALUES ('$2b$12$" + _KEY + "');", "$2b$12$" + _KEY),
    ("le digicode est 4B71, préviens le livreur", "4B71"),
    ("the security code on the back is 518, card declined", "518"),
    ("nr rej. KR 5521M stoi na moim miejscu", "KR 5521M"),
    ("call me at five five oh, nine one two, four four seven one", "five five oh, nine one two, four four seven one"),
    ("ticket from Maja (staff no. 40177), printer is dead", "40177"),
    ("warning letter for the driver (employee K-20931) please", "K-20931"),
    ("Personalnummer 60412 fehlt in der Abrechnung", "60412"),
    ("mon matricule est 7710245, comment poser un congé", "7710245"),
    ("отпуск, таб. № 05521, с понедельника", "05521"),
    ("请假条，工号B20931，谢谢", "B20931"),
    ("社員番号は71440です。申請書を書いて", "71440"),
    ("사번 2290417 연차 신청서 써줘", "2290417"),
    ("посилка не прийшла, ттн 59 0007 1123 4408, що робити", "59 0007 1123 4408"),
    ("contract number: AB90514 expires soon", "AB90514"),
    ("Versicherungsnummer 31 020187 K 612", "31 020187 K 612"),
    ("enviar una copia del número de póliza 65428", "65428"),
    ("cerere de concediu, marca 71863", "71863"),
    ("номер договору 80312", "80312"),
    ("ポリシーの契約番号は58149です", "58149"),
    ("मेरा पॉलिसी नंबर 37925 है", "37925"),
    ("我的保单号61490", "61490"),
    ("số hợp đồng 44821", "44821"),
    ("nomor rekam medis 93312", "93312"),
    ("আমার পিন ৯৫৩১ বদলাতে চাই", "৯৫৩১"),
    ("ওটিপি: 816407", "816407"),
    ("portkoden är 8824", "8824"),
    ("le code de l'immeuble est 9245", "9245"),
    ("hasło do wifi: 62814937", "62814937"),
    ("الرقم السري هو ٦٧١٤", "٦٧١٤"),
    ("קוד הכניסה לבניין 8624", "8624"),
    ("현관 비밀번호는 6193입니다", "6193"),
    ("门禁密码是9346", "9346"),
    ("รหัสประตู 6147", "6147"),
    ("mijn afspraak is op 9 maart", "9 maart"),
    ("termín mám 4. 11. a potřebuju ho přesunout", "4. 11."),
    ("我4月28日要去医院", "4月28日"),
    ("موعدي يوم ٩ نيسان", "٩ نيسان"),
    ("urodziny mam 14 sierpnia", "14 sierpnia"),
    ("bonifico su IT60 X0542 8111 0100 0000 123456 mai arrivato", "IT60 X0542 8111 0100 0000 123456"),
    ("transfer to DE89-37040044-0532013000 bounced", "DE89-37040044-0532013000"),
    ("is the pin 7731 or 9026, i have one try left", "9026"),
    ("the combination to my bike lock is 31-7-19", "31-7-19"),
    ("guest list\nTunde Bakare tunde.bakare@example.com M\nCarys Beddoe carysbeddoe@example.org S", "Carys Beddoe"),
    ("reply to Noor Haddad, nhaddad@example.com", "Noor Haddad"),
    ("我住在新北市板橋區文化路一段168巷7號3樓，天花板漏水", "新北市板橋區文化路一段168巷7號3樓"),
    ("寄到 110 台北市信義區松仁路 28 號", "台北市信義區松仁路 28 號"),
    ("kortet ender på 6042", "6042"),
    ("die Karte endet auf 6042", "6042"),
    ("卡片末四碼 6042", "6042"),
    ("με λένε στέλιο και το νοίκι ανεβαίνει", "στέλιο"),
    ("mình tên là mít, năm nay mười tuổi", "mít"),
    ("jmenuju se petra a potřebuju poradit", "petra"),
    ("jeg heter ingvild og trenger hjelp", "ingvild"),
])
def test_values_that_hand_written_prompts_left_visible(text, value):
    assert _visible_part(text, value) == ""


def test_passwords_are_hidden_but_password_questions_are_not():
    assert _visible_part("The password is Tr0ub4dor&3 for now", "Tr0ub4dor&3") == ""
    assert _visible_part("postgres://app:s3cretpw@db.example.com/main", "s3cretpw") == ""
    assert _visible_part("login admin, pass maplewood47", "maplewood47") == ""
    for question in ("How do I reset my password if the token has expired?", "Is password argon2 hashing better than password sha256?"):
        assert anonymize_prompt(question, get_aggressive_entities())["clean_prompt"] == question


@pytest.mark.parametrize(("text", "value"), [
    ("la contraseña del wifi es gatonegro88, hazme un cartel", "gatonegro88"),
    ("le mot de passe c'est Citronnelle#5 mais ça marche pas", "Citronnelle#5"),
    ("das passwort für den drucker lautet Lavendel2024!", "Lavendel2024!"),
    ("hasło do routera to Borsuk_1410, jak zmienić", "Borsuk_1410"),
    ("lösenordet är Blåbär1999 men det strular", "Blåbär1999"),
    ("Wi-Fiのパスワードはmikanbako55です", "mikanbako55"),
    ("비번이 tteokbokki!7 인데 자꾸 틀리대", "tteokbokki!7"),
    ("my login for the school portal is mrs.thackeray / Conker$Fight12 but it says invalid", "Conker$Fight12"),
    ("the alarm code is 7719 and the sitter comes on saturday", "7719"),
    ("el pin de mi tarjeta es 3390 y no me deja", "3390"),
    ("my pin is 1987", "1987"),
    ("The one-time code they texted me is 609 214, scam?", "609 214"),
    ("2fa backup codes: 8391 2204, 5517 0932, 2046 7718. where do i keep them", "8391 2204, 5517 0932, 2046 7718"),
    ("seed phrase is ladder ocean velvet cousin tomato bridge gravity pencil hollow winter magnet absurd and it fails",
     "ladder ocean velvet cousin tomato bridge gravity pencil hollow winter magnet absurd"),
    ("is this mail real? it names my card ending 4417", "4417"),
    ("mi curp es GAEL920314MDFRSN07", "GAEL920314MDFRSN07"),
])
def test_credentials_in_a_sentence_are_hidden(text, value):
    assert _visible_part(text, value) == ""


@pytest.mark.parametrize("text", [
    "What is a good password policy for a small company? length, rotation, 2fa",
    "password must contain 8 to 64 characters, one number and one symbol",
    "password reset on windows11 fails, is password hashing with SHA-256 enough?",
    "pin 13 on the arduino uno blinks twice at boot, status code 502",
    "access codes for the building in 2019 were longer",
    "what are recovery phrases in crypto and why 12 words",
    "how much for the fiscal year ending 2024",
    "Give me 5 different ways to say thank you in an email.",
    "List 10 healthy snacks please.",
    "What is 12500 divided by 8?",
    "One day has 86400 seconds, or 24 of 3600.",
    "console.log(`Total: ${total.toFixed(2)}`)",
    "from fastapi import FastAPI\n\n@app.get('/items')\ndef read_items(): return items",
    "Upgrade from v1 to v2.3.1 in Q3, please.",
    "Summarize the 3 main points in two sentences by Monday.",
    "Translate this sentence into French and explain the grammar.",
    "10 may be enough for the sauce, 12 is too much",
    "applications are accepted only for students from abroad",
    "open file: report_final.pdf, then jump to case 1000 in the switch",
    "count with me: one two three four five six seven eight nine",
    "our tracking number of open bugs went from 120 to 95",
    "a staff number of 1200 is too high for this office",
    "write to customer service or the sales team, they answer within 24 hours",
    "the student with 1200 points wins",
    "explain ISO DE89 and IT60 as country prefixes",
    "is it 1200 or 1500 calories a day",
    "Bitte erkläre mir die Bedeutung dieser Fehlermeldung und gib ein Beispiel.",
    "¿Cuál es la diferencia entre una lista y una tupla en Python?",
    "me llamo la atención ese color",
    "我住在台北，想去一條安靜的街走走",
    "Det ender på en god måde i 2027",
])
def test_ordinary_prompts_reach_the_model_unchanged(text):
    assert anonymize_prompt(text, get_aggressive_entities())["clean_prompt"] == text


def test_placeholders_do_not_swallow_the_spaces_around_a_value():
    result = anonymize_prompt("My NI number is AB 12 34 56 C and I live at Flat 7, 12 Church Lane", get_aggressive_entities())
    assert result["clean_prompt"] == "My NI number is <UK_NINO_1> and I live at <ADDRESS_2>, <ADDRESS_1>"


@pytest.mark.parametrize(("text", "clean"), [
    ("Write to sam.rivera@acme.com (+1 415-555-0192): we refunded $420 to card 4111 1111 1111 1111 today.",
     "Write to <EMAIL_ADDRESS_1> (<PHONE_NUMBER_1>): we refunded $420 to card <CREDIT_CARD_1> today."),
    ("call (415) 555-0192 please", "call <PHONE_NUMBER_1> please"),
    ("paid with Mastercard - 1137 today", "paid with <CREDIT_CARD_LAST4_1> today"),
])
def test_a_label_takes_no_word_or_bracket_beside_the_value(text, clean):
    assert anonymize_prompt(text, get_aggressive_entities())["clean_prompt"] == clean


def test_later_mentions_of_a_known_person_are_hidden_too():
    text = "John Smith called. Smith's lease ends soon, so john smith wants a reply."
    clean = anonymize_prompt(text, get_aggressive_entities())["clean_prompt"].lower()
    assert "smith" not in clean and "john" not in clean


def test_replacement_leaves_longer_words_alone():
    text = "Ann Lee called. Ann wants the Announcement today. Paris is fine, the Parish is not. ID user_Ann, Ann's."
    result = anonymize_prompt(text, get_aggressive_entities())
    assert "the Announcement today" in result["clean_prompt"] and "the Parish is not" in result["clean_prompt"]
    assert not re.search(r"\bAnn\b|_Ann\b|\bParis\b", result["clean_prompt"])

    # Chinese has no spaces between words, so a repeat inside a run of characters still counts.
    clean = anonymize_prompt("联系人：王小明。请告诉王小明明天来。", get_aggressive_entities())["clean_prompt"]
    assert "王小明" not in clean


@pytest.mark.parametrize("unit", ["A.", "a-", "1.", "a at a ", "`", "मकान नंबर 1 अ ", "Aa ", "1 "])
def test_no_rule_needs_quadratic_time(unit):
    from pii_recognizers import get_custom_recognizers

    text = unit * (20_000 // len(unit))
    started = time.process_time()
    for recognizer in get_custom_recognizers():
        for pattern in getattr(recognizer, "patterns", None) or []:
            for _ in re_module.finditer(pattern.regex, text, re_module.I | re_module.M | re_module.S):
                pass
    assert time.process_time() - started < 5


@pytest.mark.parametrize("text", [
    "My password is <SECRET_1> and it works",
    "Remember: password is <SECRET_1>. What is it?",
    "token: <SECRET_12>",
])
def test_a_label_from_an_earlier_turn_is_not_hidden_again(text):
    result = anonymize_prompt(text, entities=get_aggressive_entities())
    assert result == {"clean_prompt": text, "pii_parameters": {}}
    # A real value beside a label still is.
    mixed = anonymize_prompt("My password is <SECRET_1>hunter2-Blue!", entities=get_aggressive_entities())
    assert "hunter2" not in mixed["clean_prompt"]


@pytest.mark.parametrize(("text", "label"), [
    ("Call 888-555-0142 now to get your refund.", "PHONE_NUMBER"),  # it passes the check of an NHS number, too
    ("My NHS number is 888 555 0142.", "UK_NHS"),
])
def test_a_phone_number_is_no_health_number(text, label):
    clean = anonymize_prompt(text)["clean_prompt"]
    assert f"<{label}_1>" in clean and "0142" not in clean, clean


def test_equal_scores_give_the_same_label_in_every_process():
    # Presidio returns hits in the order of a set, which another process can order differently.
    hits = [SimpleNamespace(start=4, end=12, entity_type=entity, score=0.7) for entity in ("RECEIPT_NUMBER", "NATIONAL_ID")]
    for order in (hits, hits[::-1]):
        analyzer = SimpleNamespace(analyze=lambda text, order=order, **_: order, registry=SimpleNamespace(recognizers=[]))
        assert [hit.entity_type for hit in analyze_private_text(analyzer, "MRN 00482913", entities=["NATIONAL_ID"])] == ["NATIONAL_ID"]


def test_the_address_of_a_department_does_not_make_its_name_a_person():
    clean = anonymize_prompt("ask customer service customer.service@example.com", get_aggressive_entities())["clean_prompt"]
    assert clean == "ask customer service <EMAIL_ADDRESS_1>"


@pytest.mark.parametrize("separator", [" | ", ",", ";", "\t"])
def test_local_phone_numbers_in_table_rows(separator):
    text = (f"555-0112{separator}a\r\nb{separator}555-0147{separator}yes\r\n"
            f"c{separator}555-0186\r\n")
    result = anonymize_prompt(text, ["PHONE_NUMBER"])
    assert set(result["pii_parameters"].values()) == {"555-0112", "555-0147", "555-0186"}


@pytest.mark.parametrize("text", [
    "password hashing with 600000 iterations",
    "le code de la route compte 2500 articles",
    "the contract is worth 45000 euros",
    "marca 12 productos en la lista",
    "密码长度至少12位",
    "kód programu má 1200 řádků",
    "calculate 325-1024 and 417-1536",
    "product | ABC-564-0190 | v1",
])
def test_numeric_context_without_identifiers(text):
    assert anonymize_prompt(text, ["SECRET", "NATIONAL_ID", "PHONE_NUMBER"])["clean_prompt"] == text


def test_gps_degrees_filepaths_device_serials_and_technical_code_exclusions():
    private = (
        "GPS 37.7749° N, 122.4194° W and lat: 51.5074, lon: -0.1278; "
        'File "/Users/bogdan.ilic/src/app.py" and /home/elena.morozova/notes.txt; '
        "Serial: C02ZN123MD6R"
    )
    redacted = anonymize_prompt(private, get_aggressive_entities())["clean_prompt"]
    for secret in ("37.7749", "51.5074", "bogdan.ilic", "elena.morozova", "C02ZN123MD6R"):
        assert secret not in redacted, redacted

    harmless = "Error ORA-12541 hex 0x80070057 patch KB5034441 order 114-7720931-4402618 env process.env.KUNDE_NAME user your_user"
    assert anonymize_prompt(harmless, get_aggressive_entities())["clean_prompt"] == harmless
