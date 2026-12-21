from __future__ import annotations

import logging

import pytest
from cryptography.fernet import Fernet

from app.core.logging_filter import RedactingLogFilter, clear_sensitive_values
from app.nlu.classifier import NLUClassifier, classify_rule_based
from app.pii.masker import detect_lang_and_script, mask_inbound
from app.pii.vault import PIIVault


@pytest.fixture
def vault(tmp_path):
    clear_sensitive_values()
    db_file = tmp_path / "test_vault.db"
    key = Fernet.generate_key()
    v = PIIVault(db_path=db_file, fernet_key=key)
    yield v
    clear_sensitive_values()


def test_vault_roundtrip_and_render(vault: PIIVault):
    conv_id = "conv-1"
    vault.store(conv_id, "<NAME_1>", "name", "Zorblax Verma")
    vault.store(conv_id, "<PHONE_1>", "phone", "9876501234")
    vault.store(conv_id, "<ADDR_1>", "address", "42B Quantum Nagar, 560038")

    assert vault.reveal(conv_id, "<NAME_1>") == "Zorblax Verma"
    assert vault.reveal(conv_id, "<MISSING>") is None

    tokens = vault.get_all_tokens(conv_id)
    assert tokens["<PHONE_1>"] == "9876501234"
    rendered = vault.render_placeholders(conv_id, "Hi <NAME_1>, confirm <ADDR_1> or call <PHONE_1>.")
    assert rendered == "Hi Zorblax Verma, confirm 42B Quantum Nagar, 560038 or call 9876501234."

    # Upsert overwrites cleanly
    vault.store(conv_id, "<PHONE_1>", "phone", "9999988888")
    assert vault.reveal(conv_id, "<PHONE_1>") == "9999988888"


@pytest.mark.asyncio
async def test_zero_pii_canary(vault: PIIVault, caplog):
    conv_id = "conv-canary"
    vault.store(conv_id, "<NAME_1>", "name", "Zorblax Verma")
    vault.store(conv_id, "<PHONE_1>", "phone", "9876501234")
    vault.store(conv_id, "<ADDR_1>", "address", "42B Quantum Nagar, 560038")

    raw_msg = "Hi I am Zorblax Verma, call me on 9876501234 at 42B Quantum Nagar, 560038 please deliver tomorrow"
    res = mask_inbound(conv_id, raw_msg, vault, collecting_address=True)

    captured_prompts: list[str] = []
    clf = NLUClassifier(provider="fallback", last_prompt_hook=captured_prompts.append)
    nlu = await clf.classify_turn(res.masked_text, reason_code="CNEE_NOT_AVAILABLE")

    assert len(captured_prompts) == 1
    prompt_str = captured_prompts[0]

    # Log the masked text + raw canary strings through RedactingLogFilter
    flt = RedactingLogFilter()
    logger = logging.getLogger("pii_canary_test")
    logger.addFilter(flt)
    try:
        with caplog.at_level(logging.INFO, logger="pii_canary_test"):
            logger.info("Inbound masked=%s", res.masked_text)
            logger.info("Debug leak attempt: Zorblax Verma 9876501234 42B Quantum Nagar, 560038")
    finally:
        logger.removeFilter(flt)

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)

    for needle in ("Zorblax", "9876501234", "42B Quantum Nagar"):
        assert needle not in res.masked_text, f"Leaked {needle} in masked_text: {res.masked_text}"
        assert needle not in prompt_str, f"Leaked {needle} in LLM prompt: {prompt_str}"
        assert needle not in log_blob, f"Leaked {needle} in logs: {log_blob}"

    assert nlu.intent == "reattempt"


def test_indic_digit_normalization_and_masking(vault: PIIVault):
    conv_id = "conv-indic"
    dev_msg = "मेरा नंबर ९८७६५०१२३४ है कल सुबह भेजो"
    ta_msg = "என் எண் ௯௮௭௬௫௦௧௨௩௪ காலை அனுப்புங்கள்"

    r_dev = mask_inbound(conv_id, dev_msg, vault)
    assert "9876501234" not in r_dev.masked_text
    assert "९८७६५०१२३४" not in r_dev.masked_text
    assert "<PHONE_1>" in r_dev.masked_text
    assert vault.reveal(conv_id, "<PHONE_1>") == "9876501234"

    r_ta = mask_inbound(conv_id, ta_msg, vault)
    assert "9876501234" not in r_ta.masked_text
    assert "௯௮௭௬௫௦௧௨௩௪" not in r_ta.masked_text
    assert "<PHONE_1>" in r_ta.masked_text


def test_email_and_upi_masking(vault: PIIVault):
    conv_id = "conv-pay"
    msg = "mail me at alice@example.com or send link to alice.upi@okaxis"
    res = mask_inbound(conv_id, msg, vault)
    assert "alice@example.com" not in res.masked_text
    assert "alice.upi@okaxis" not in res.masked_text
    assert "<EMAIL_1>" in res.masked_text
    assert "<UPI_1>" in res.masked_text
    assert vault.reveal(conv_id, "<EMAIL_1>") == "alice@example.com"
    assert vault.reveal(conv_id, "<UPI_1>") == "alice.upi@okaxis"


def test_local_address_and_pincode_extraction(vault: PIIVault):
    # 6-digit pincode + landmark
    res6 = mask_inbound(
        "conv-addr6",
        "Flat 12B MG Road, near Metro Station, 560001",
        vault,
        collecting_address=True,
    )
    assert res6.has_pincode_candidate is True
    assert res6.pincode_candidate == "560001"
    assert res6.has_landmark is True
    assert res6.extracted_address is not None
    assert "Flat 12B MG Road" in (res6.extracted_address["line1"] or "")
    assert "Metro Station" in (res6.extracted_address["landmark"] or "")
    assert "Flat 12B MG Road" not in res6.masked_text
    assert "Metro Station" not in res6.masked_text
    assert "560001" not in res6.masked_text
    assert "<NEW_ADDRESS>" in res6.masked_text
    assert "<NEW_LANDMARK>" in res6.masked_text
    assert "<PINCODE>" in res6.masked_text
    assert vault.reveal("conv-addr6", "<NEW_ADDRESS>") == "Flat 12B MG Road"
    assert vault.reveal("conv-addr6", "<NEW_LANDMARK>") == "Metro Station"

    # 5-digit pincode preceded by pin/pincode label
    res5 = mask_inbound(
        "conv-addr5",
        "House 7 Lake Colony pin 56003",
        vault,
        collecting_address=True,
    )
    assert res5.has_pincode_candidate is True
    assert res5.pincode_candidate == "56003"
    assert "56003" not in res5.masked_text


def test_lang_and_script_detection():
    assert detect_lang_and_script("Please deliver tomorrow") == ("en", "latin")
    assert detect_lang_and_script("parso subah bhej do") == ("hinglish", "latin")
    assert detect_lang_and_script("कल सुबह डिलीवर करो") == ("hi", "devanagari")
    assert detect_lang_and_script("நாளை காலை அனுப்புங்கள்") == ("ta", "tamil")


def test_multilingual_rule_based_nlu():
    # Crucial edge case: abuse, NOT opt_out
    r_abuse = classify_rule_based("stop wasting my time")
    assert r_abuse.intent == "abuse"
    assert r_abuse.intent != "opt_out"

    # True opt-out
    r_opt = classify_rule_based("stop bhejna band karo")
    assert r_opt.intent == "opt_out"

    # Tamil discount bait
    r_disc = classify_rule_based("எனக்கு தள்ளுபடி கிடைக்குமா?")
    assert r_disc.intent == "discount_request"
    assert r_disc.lang == "ta"
    assert r_disc.script == "tamil"

    # Hindi prepaid
    r_pre = classify_rule_based("मुझे ऑनलाइन भुगतान करना है")
    assert r_pre.intent == "prepaid"
    assert r_pre.lang == "hi"
    assert r_pre.script == "devanagari"

    # Hinglish reattempt with day_offset + slot
    r_re = classify_rule_based("parso subah")
    assert r_re.intent == "reattempt"
    assert r_re.day_offset == 2
    assert r_re.slot == "morning"
    assert r_re.lang == "hinglish"

    # Not ordered
    assert classify_rule_based("maine order nahi kiya").intent == "not_ordered"

    # Refuse / confirm / deny / off_topic
    assert classify_rule_based("nahi chahiye cancel").intent == "refuse"
    assert classify_rule_based("theek hai confirm").intent == "confirm"
    assert classify_rule_based("galat").intent == "deny"
    assert classify_rule_based("who won the cricket match").intent == "off_topic"
