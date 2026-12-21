"""Offline checks for El Grande's Qwen paragraph gates."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from enrichment import llm_writer


SOURCE = ("Baker Roofing provides residential roof repair and roof replacement. "
          "The company serves homes throughout Manistee County and operates a local crew. "
          "Services include emergency storm repair, roof inspections, shingle replacement, "
          "and gutter repair. It also works on historic homes and new construction projects "
          'across several nearby townships. The site calls these "historic-home projects." '
          "Business inquiries are handled through its website. "
          "The company owns an imaginary fleet of 19 trucks.")
LEAD = {
    "place_key": "test-roofing",
    "name": "Baker Roofing",
    "category": "Roofing contractor",
    "address": "Manistee County",
    "website": "https://example.test",
    "fit_reason": "Local roofing company",
}
SECTIONS = {
    "tailored_benefit": {
        "cleanouts": "Your roofing business could use cleanouts to help clear outdated materials or fixtures from a shop and free room for supplies between seasonal projects.",
        "routine_trash": "Your roofing business could use scheduled business trash pickup to simplify disposal of packaging and ordinary waste between roof replacement projects.",
        "scrap_metal": "Your roofing business could use scrap metal collection to keep cut metal flashing and other recyclable offcuts separate from ordinary job-site debris.",
        "construction_debris": "Your roofing business could use construction debris removal to help keep job sites clear while crews replace shingles and repair roofs.",
        "vehicle_maintenance": "Your roofing business could use vehicle maintenance to help keep work trucks ready to carry crews and materials between job sites.",
        "snow_removal": "Your roofing business could use snow plowing to help keep a business parking area and work access clear during winter weather.",
    }
}


def qwen_result(operation, source_text):
    section = operation.removeprefix("write_outreach_")
    import json
    packet = json.loads(source_text)
    selected = packet["controller_selected_service_recommendations"]
    return {"text": " ".join(
        SECTIONS[section][item["service_id"]] for item in selected)}


class WriterStageGateTests(unittest.TestCase):
    def setUp(self):
        self.contact_patch = patch.dict(llm_writer.OUTREACH_IDENTITY, {
            "phone": "(231) 555-0100",
            "email": "contact@allbydevoll.test",
            "website": "allbydevoll.test",
        })
        self.contact_patch.start()

    def tearDown(self):
        self.contact_patch.stop()

    def test_sections_run_sequentially_and_save_only_after_all_pass(self):
        calls = []
        packets = []
        prompts = []

        def fake_complete_json(**kwargs):
            calls.append(kwargs["operation"])
            packets.append(kwargs["source_text"])
            prompts.append(kwargs["system_prompt"])
            self.assertTrue(kwargs["prefilled_facts"])
            self.assertTrue(all(set(item) == {"quote", "fact"}
                                for item in kwargs["prefilled_facts"]))
            packet = __import__("json").loads(kwargs["source_text"])
            packet_quotes = {item["quote"] for item in packet["verified_website_quotes"]}
            self.assertTrue(all(item["quote"] in packet_quotes
                                for item in kwargs["prefilled_facts"]))
            self.assertNotIn("imaginary fleet of 19 trucks", kwargs["source_text"])
            return qwen_result(kwargs["operation"], kwargs["source_text"])

        with patch.object(llm_writer, "complete_json", side_effect=fake_complete_json):
            output = llm_writer.compose_emails(LEAD, SOURCE)

        self.assertIsNotNone(output)
        self.assertEqual(len(calls), 3)  # Qwen supplies only the personalized slot
        self.assertEqual(calls, ["write_outreach_tailored_benefit"] * 3)
        self.assertNotIn("imaginary fleet of 19 trucks", packets[0])
        source_quotes = [item["quote"] for item in
                         __import__("json").loads(packets[0])["verified_website_quotes"]]
        self.assertTrue(source_quotes)
        self.assertTrue(all(quote not in prompts[0] for quote in source_quotes))
        self.assertIn("CONTROLLER-SELECTED SERVICE PLAN", prompts[0])
        self.assertLess(len(prompts[0].encode("utf-8")), 4096)
        draft = __import__("json").loads(output)
        self.assertTrue(llm_writer.validate_saved_draft(LEAD, draft, SOURCE))
        self.assertEqual(len(draft["steps"]), 3)
        self.assertEqual(draft["steps"][0]["sections"]["greeting"],
                         "Hello Baker Roofing team,")
        self.assertIn("Thank you", draft["steps"][0]["sections"]["closing"])
        self.assertIn("Have a blessed day", draft["steps"][0]["sections"]["closing"])
        self.assertIn("All By DeVoll", draft["steps"][0]["sections"]["business_intro"])
        self.assertIn("mobile mechanic service based in Manistee County",
                      draft["steps"][0]["sections"]["business_intro"])
        self.assertIn("After reviewing your website",
                      draft["steps"][0]["sections"]["research_intro"])
        invitation = draft["steps"][0]["sections"]["invitation"]
        self.assertIn("(231) 555-0100", invitation)
        self.assertIn("contact@allbydevoll.test", invitation)
        self.assertIn("https://allbydevoll.test", invitation)
        service_ids = draft["steps"][0]["service_ids"]
        self.assertGreaterEqual(len(service_ids), 2)
        self.assertEqual(draft["steps"][0]["sections"]["tailored_benefit"],
                         " ".join(SECTIONS["tailored_benefit"][service_id]
                                   for service_id in service_ids))

    def test_phone_is_optional_and_email_website_remain_in_invitation(self):
        with patch.dict(llm_writer.OUTREACH_IDENTITY, {"phone": ""}):
            with patch.object(
                    llm_writer, "complete_json",
                    side_effect=lambda **kwargs: qwen_result(kwargs["operation"], kwargs["source_text"])):
                output = llm_writer.compose_emails(LEAD, SOURCE)

            self.assertIsNotNone(output)
            draft = __import__("json").loads(output)
            invitation = draft["steps"][0]["sections"]["invitation"]
            self.assertNotIn("phone", invitation.lower())
            self.assertIn("contact@allbydevoll.test", invitation)
            self.assertIn("https://allbydevoll.test", invitation)
            self.assertTrue(llm_writer.validate_saved_draft(LEAD, draft, SOURCE))

    def test_writer_leaves_checkpoint_identity_to_request_aware_client(self):
        task_ids = []

        def fake_complete_json(**kwargs):
            task_ids.append(kwargs.get("task_id"))
            return qwen_result(kwargs["operation"], kwargs["source_text"])

        changed_site = SOURCE.replace(
            "provides residential roof repair",
            "provides commercial roof repair", 1)
        with patch.object(llm_writer, "complete_json", side_effect=fake_complete_json):
            first = llm_writer.compose_emails(LEAD, SOURCE)
            repeated = llm_writer.compose_emails(LEAD, SOURCE)
            revised = llm_writer.compose_emails(LEAD, changed_site)

        self.assertIsNotNone(first)
        self.assertIsNotNone(repeated)
        self.assertIsNotNone(revised)
        self.assertEqual(len(task_ids), 9)
        self.assertTrue(all(task_id is None for task_id in task_ids))

    def test_invalid_benefit_retries_with_exact_gate_feedback(self):
        calls = []
        prompts = []

        def fake_complete_json(**kwargs):
            calls.append(kwargs["operation"])
            prompts.append(kwargs["system_prompt"])
            return {"text": "The business may benefit."}

        failure = {}
        with patch.object(llm_writer, "complete_json", side_effect=fake_complete_json):
            output = llm_writer.compose_emails(LEAD, SOURCE, diagnostics=failure)

        self.assertIsNone(output)
        self.assertEqual(calls, ["write_outreach_tailored_benefit"] * 3)
        self.assertNotIn("REWRITE THE PARAGRAPH", prompts[0])
        self.assertIn("REWRITE THE PARAGRAPH", prompts[1])
        self.assertEqual(failure["section"], "tailored_benefit")
        self.assertNotIn("word count", failure["reason"])
        self.assertEqual(failure["attempt"], 3)

    def test_short_researched_benefit_passes_without_word_count_gate(self):
        research = {"service_matches": [{
            "service_id": "routine_trash",
            "reason": "Roofing contractors generate packaging and ordinary waste.",
        }]}
        service = [{"id": "routine_trash", "description": "scheduled business trash pickup"}]
        errors = llm_writer._section_gate_errors(
            "tailored_benefit",
            "Your roofing business could use scheduled business trash pickup.",
            lead={"name": "Baker Roofing", "category": "Roofing contractor"},
            research=research, service=service)
        self.assertEqual(errors, [])

    def test_property_holding_company_gets_operations_based_service_fits(self):
        lead = {**LEAD, "name": "Tommy General Company",
                "category": "Holding company",
                "fit_reason": "Portfolio company with commercial property operations"}
        site = ("Tommy General Company is a holding company with a portfolio of operating "
                "businesses and commercial properties. The company owns and manages facilities "
                "used by its subsidiaries, including shared offices and service locations. "
                "Its website lists its business divisions, leadership, and contact details. "
                "The company describes its long-term ownership of local operating businesses.")
        research = llm_writer._make_research(lead, site)
        self.assertIsNotNone(research)
        ids = [item["service_id"] for item in research["service_matches"]]
        self.assertIn("routine_trash", ids)
        self.assertIn("snow_removal", ids)
        self.assertTrue(all("possible fit" in item["reason"] or
                            "If " in item["reason"]
                            for item in research["service_matches"]))

    def test_industrial_site_maps_operations_to_scrap_without_claiming_need(self):
        lead = {**LEAD, "category": "Metal fabrication and manufacturing"}
        site = ("The company manufactures metal components and operates a fabrication "
                "shop with welding, machining, and production capabilities. Its team builds "
                "custom steel assemblies for industrial customers. The website describes "
                "its services, capabilities, and local facility. Contact the company for "
                "information about its fabrication work.")
        research = llm_writer._make_research(lead, site)
        self.assertIsNotNone(research)
        scrap = next(item for item in research["service_matches"]
                     if item["service_id"] == "scrap_metal")
        self.assertIn("possible fit", scrap["reason"])
        self.assertNotIn("needs scrap", scrap["reason"].lower())

    def test_long_collapsed_site_text_is_split_into_verified_quotes(self):
        lead = {**LEAD, "name": "Tommy General Company",
                "category": "Holding company"}
        site = ("Tommy General Company is a holding company with operating businesses "
                "and commercial properties " * 18).strip()
        research = llm_writer._make_research(lead, site)
        self.assertIsNotNone(research)
        quotes = [fact["quote"] for fact in research["facts"]]
        self.assertTrue(quotes)
        self.assertTrue(all(len(quote) <= 300 for quote in quotes))
        self.assertTrue(all(quote in " ".join(site.split()) for quote in quotes))
        self.assertIn("snow_removal",
                      [item["service_id"] for item in research["service_matches"]])

    def test_short_readable_site_text_uses_business_category(self):
        lead = {**LEAD, "name": "Tommy General Company",
                "category": "Holding company"}
        site = "Tommy General Company"
        research = llm_writer._make_research(lead, site)
        self.assertIsNotNone(research)
        self.assertEqual(research["facts"][0]["quote"], site)
        self.assertIn("routine_trash",
                      [item["service_id"] for item in research["service_matches"]])

    def test_unclassified_readable_business_is_not_rejected(self):
        lead = {**LEAD, "category": "Local organization", "fit_reason": "Unknown"}
        neutral = ("The organization shares information about its history, current leadership, "
                   "and general values. Its website explains how visitors can find opening "
                   "details, contact information, and recent announcements. The organization "
                   "does not identify an operational category in the available public text.")
        research = llm_writer._make_research(lead, neutral)
        self.assertIsNotNone(research)
        ids = [item["service_id"] for item in research["service_matches"]]
        self.assertEqual(ids, ["routine_trash", "cleanouts", "snow_removal"])
        self.assertTrue(all("If " in item["reason"] for item in research["service_matches"]))


    def test_custom_operator_template_and_services_replace_hardcoded_shop_copy(self):
        import config
        services, keywords = config.parse_outreach_services(
            "commercial_plumbing: commercial plumbing maintenance; "
            "emergency leak repair; drain clearing"
        )
        self.assertEqual(
            list(services.keys()),
            ["commercial_plumbing", "emergency_leak_repair", "drain_clearing"],
        )
        self.assertIn("plumbing", keywords["commercial_plumbing"])
        self.assertIn("leak", keywords["emergency_leak_repair"])

        custom_identity = {
            "from_name": "Jordan Lee",
            "title": "Owner",
            "business_name": "North Star Plumbing",
            "phone": "(555) 234-5678",
            "email": "hello@northstarplumbing.test",
            "website": "northstarplumbing.test",
            "reply_note": "Reply STOP to opt out.",
        }
        custom_offer = {
            "what_you_sell": "North Star Plumbing handles commercial plumbing maintenance, emergency leak repair, and drain clearing.",
            "services": services,
            "service_keywords": keywords,
            "angle": "Provide a reliable local plumbing partner for routine facility upkeep.",
        }
        custom_template = {
            "greeting": "Hi {prospect_name} team,",
            "business_intro": "This is {sender}, {title}, with {business_name}. We handle {services}.",
            "research_intro": "After looking at your site, here are options that could fit your operation:",
            "invitation": "Reach out at {email}, call {phone}, or visit {website}.",
            "closing": "Thanks for your time and consideration.",
            "subjects": ["commercial plumbing support", "quick follow up", "closing the loop"],
            "model_instructions": "Keep sentences crisp and focus on preventing facility downtime.",
        }
        lead = {
            "id": 99,
            "place_key": "place:oak-bistro",
            "name": "Oak Street Bistro",
            "category": "Restaurant and commercial kitchen",
            "address": "100 Oak St",
            "website": "https://oakstreetbistro.test",
            "fit_reason": "Busy restaurant kitchen with daily dishwashing and drain lines",
        }
        site = (
            "Oak Street Bistro operates a full-service restaurant and commercial kitchen "
            "serving lunch and dinner daily. Our facility manages high-volume plumbing, "
            "grease traps, and drain lines across two dining rooms."
        )
        seen_prompts = []

        def fake_qwen(**kwargs):
            seen_prompts.append(kwargs["system_prompt"])
            packet = __import__("json").loads(kwargs["source_text"])
            self.assertEqual(packet["company_angle"], custom_offer["angle"])
            return {
                "text": (
                    "Your restaurant could use commercial plumbing "
                    "maintenance to keep fixtures running smoothly, emergency leak repair "
                    "to help avoid kitchen downtime if a pipe issue arises, and drain "
                    "clearing could support high-volume drain lines if useful."
                )
            }

        with (
            patch.dict(llm_writer.OUTREACH_IDENTITY, custom_identity, clear=False),
            patch.dict(llm_writer.OUTREACH_OFFER, custom_offer, clear=False),
            patch.dict(llm_writer.OUTREACH_TEMPLATE, custom_template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            output = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(output, f"custom template failed: {diag}")
            draft = __import__("json").loads(output)
            self.assertTrue(llm_writer.validate_saved_draft(lead, draft, site))

            self.assertEqual([s["subject"] for s in draft["steps"]], custom_template["subjects"])
            sec0 = draft["steps"][0]["sections"]
            self.assertEqual(sec0["greeting"], "Hi Oak Street Bistro team,")
            self.assertIn("North Star Plumbing", sec0["business_intro"])
            self.assertIn("Jordan Lee", sec0["business_intro"])
            self.assertIn("commercial plumbing maintenance", sec0["business_intro"])
            self.assertNotIn("All By DeVoll", output)
            self.assertNotIn("Manistee County", output)
            self.assertNotIn("blessed day", output)
            self.assertIn("(555) 234-5678", sec0["invitation"])
            self.assertIn("hello@northstarplumbing.test", sec0["invitation"])
            self.assertIn("https://northstarplumbing.test", sec0["invitation"])
            self.assertTrue(any("preventing facility downtime" in p for p in seen_prompts))

        # Without a phone number, {phone} in the custom invitation is cleanly omitted.
        with (
            patch.dict(llm_writer.OUTREACH_IDENTITY, {**custom_identity, "phone": ""}, clear=False),
            patch.dict(llm_writer.OUTREACH_OFFER, custom_offer, clear=False),
            patch.dict(llm_writer.OUTREACH_TEMPLATE, custom_template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            output_no_phone = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(output_no_phone, f"no-phone custom template failed: {diag}")
            draft_no_phone = __import__("json").loads(output_no_phone)
            self.assertTrue(llm_writer.validate_saved_draft(lead, draft_no_phone, site))
            inv_no_phone = draft_no_phone["steps"][0]["sections"]["invitation"]
            self.assertNotIn("{phone}", inv_no_phone)
            self.assertNotIn("call", inv_no_phone.lower())
            self.assertIn("hello@northstarplumbing.test", inv_no_phone)
            self.assertIn("https://northstarplumbing.test", inv_no_phone)


    def test_strict_framework_with_stacked_contacts_and_location(self):
        """Verify the strict intro -> location/services -> website benefit -> stacked contact -> blessed day framework."""
        strict_identity = {
            "from_name": "Isaiz Tomey",
            "title": "Owner",
            "business_name": "Tomey General Company",
            "tagline": "local service and repair company",
            "location": "Manistee County, Michigan",
            "phone": "(555) 234-5678",
            "email": "hello@tomeygeneral.test",
            "website": "tomeygeneral.test",
        }
        strict_template = {
            "greeting": "Hi, this is {sender} with {company}.",
            "business_intro": "We are a {tagline} based in {location}, and we provide {services}.",
            "research_intro": "After looking at your website, we believe you would benefit from:",
            "invitation": (
                "If you would like to reach out to us for a quote, feel free to contact us "
                "in whichever way you deem most convenient: || {phone} || {email} || {website}"
            ),
            "closing": (
                "Thank you for taking your time to read our message, and we look forward "
                "to hearing from you. Have a blessed day."
            ),
            "subjects": ["a quick question for your team", "following up", "closing the loop"],
            "model_instructions": "",
        }
        strict_offer = {
            "what_you_sell": "commercial maintenance and hauling",
            "services": {"roof_debris": "construction debris hauling"},
            "service_keywords": {"roof_debris": ["roof", "debris", "crew", "hauling"]},
        }
        lead = dict(LEAD)
        site = SOURCE

        def fake_qwen(*args, **kwargs):
            return {
                "text": (
                    "Construction debris hauling could support your roofing crew on local residential "
                    "projects by keeping job sites clear as tear-off work wraps up."
                )
            }

        with (
            patch.dict(llm_writer.OUTREACH_IDENTITY, strict_identity, clear=False),
            patch.dict(llm_writer.OUTREACH_OFFER, strict_offer, clear=False),
            patch.dict(llm_writer.OUTREACH_TEMPLATE, strict_template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            output = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(output, f"strict framework failed: {diag}")
            draft = __import__("json").loads(output)
            self.assertTrue(llm_writer.validate_saved_draft(lead, draft, site))
            sec0 = draft["steps"][0]["sections"]
            self.assertEqual(sec0["greeting"], "Hi, this is Isaiz Tomey with Tomey General Company.")
            self.assertEqual(
                sec0["business_intro"],
                "We are a local service and repair company based in Manistee County, Michigan, "
                "and we provide construction debris hauling.",
            )
            self.assertEqual(
                sec0["research_intro"],
                "After looking at your website, we believe you would benefit from:",
            )
            self.assertEqual(
                sec0["invitation"].splitlines(),
                [
                    "If you would like to reach out to us for a quote, feel free to contact us in whichever way you deem most convenient:",
                    "(555) 234-5678",
                    "hello@tomeygeneral.test",
                    "https://tomeygeneral.test",
                ],
            )
            self.assertEqual(
                sec0["closing"],
                "Thank you for taking your time to read our message, and we look forward to hearing from you. Have a blessed day.",
            )

    def test_first_contact_outreach_template_with_and_without_phone(self):
        """Verify the default first-contact outreach structure and clean phone omission."""
        template = {
            "greeting": "Hi, this is {sender} from {company}.",
            "business_intro": "We are a {tagline} based in {location}, serving the local area with {services}.",
            "research_intro": "We were looking at your website, and we believe that we would be able to help you out with:",
            "invitation": (
                "If any of this interests you, and you would like to get in touch with us, "
                "feel free to choose from our many options: || "
                "You can reply to this email ({email}) || "
                "Call us at {phone} || "
                "Or get a hold of us through our website at {website}"
            ),
            "closing": "Thank you, and have a blessed day.",
            "subjects": ["a local service question", "following up", "closing the loop"],
            "model_instructions": "",
        }
        offer = {
            "what_you_sell": "commercial maintenance and hauling",
            "services": {"roof_debris": "construction debris hauling"},
            "service_keywords": {"roof_debris": ["roof", "debris", "crew", "hauling"]},
        }
        lead = dict(LEAD)
        site = SOURCE

        def fake_qwen(*args, **kwargs):
            return {
                "text": (
                    "Construction debris hauling could support your roofing crew on local residential "
                    "projects by keeping job sites clear as tear-off work wraps up."
                )
            }

        with (
            patch.dict(llm_writer.OUTREACH_IDENTITY, {
                "business_name": "Tomey General Company",
                "from_name": "Isaiz Tomey",
                "title": "Owner",
                "tagline": "local service and repair company",
                "location": "Manistee County, Michigan",
                "phone": "(555) 234-5678",
                "email": "hello@tomeygeneral.test",
                "website": "tomeygeneral.test",
            }, clear=False),
            patch.dict(llm_writer.OUTREACH_OFFER, offer, clear=False),
            patch.dict(llm_writer.OUTREACH_TEMPLATE, template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            raw = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(raw, f"first contact template failed: {diag}")
            draft = __import__("json").loads(raw)
            self.assertTrue(llm_writer.validate_saved_draft(lead, draft, site))
            sec0 = draft["steps"][0]["sections"]
            self.assertEqual(sec0["greeting"], "Hi, this is Isaiz Tomey from Tomey General Company.")
            self.assertEqual(
                sec0["business_intro"],
                "We are a local service and repair company based in Manistee County, Michigan, "
                "serving the local area with construction debris hauling.",
            )
            self.assertEqual(
                sec0["research_intro"],
                "We were looking at your website, and we believe that we would be able to help you out with:",
            )
            self.assertEqual(
                sec0["invitation"].splitlines(),
                [
                    "If any of this interests you, and you would like to get in touch with us, feel free to choose from our many options:",
                    "You can reply to this email (hello@tomeygeneral.test)",
                    "Call us at (555) 234-5678",
                    "Or get a hold of us through our website at https://tomeygeneral.test",
                ],
            )
            self.assertEqual(sec0["closing"], "Thank you, and have a blessed day.")

        # When phone is empty, the entire "Call us at {phone}" line is omitted cleanly.
        with (
            patch.dict(llm_writer.OUTREACH_IDENTITY, {
                "business_name": "Tomey General Company",
                "from_name": "Isaiz Tomey",
                "title": "Owner",
                "tagline": "local service and repair company",
                "location": "Manistee County, Michigan",
                "phone": "",
                "email": "hello@tomeygeneral.test",
                "website": "tomeygeneral.test",
            }, clear=False),
            patch.dict(llm_writer.OUTREACH_OFFER, offer, clear=False),
            patch.dict(llm_writer.OUTREACH_TEMPLATE, template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            raw_no_phone = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(raw_no_phone, f"no-phone template failed: {diag}")
            inv_lines = __import__("json").loads(raw_no_phone)["steps"][0]["sections"]["invitation"].splitlines()
            self.assertEqual(
                inv_lines,
                [
                    "If any of this interests you, and you would like to get in touch with us, feel free to choose from our many options:",
                    "You can reply to this email (hello@tomeygeneral.test)",
                    "Or get a hold of us through our website at https://tomeygeneral.test",
                ],
            )


    def test_multi_service_intro_uses_and_and_prose_blocks_double_website_intro(self):
        """Multi-service intro joins with 'and'; tailored_benefit rejects redundant website double-intro."""
        template = {
            "greeting": "Hi, this is {sender} from {company}.",
            "intro": "We are a {tagline} based in {location}, serving the local area with {services}.",
            "research_intro": "We were looking at your website, and we believe that we would be able to help you out with:",
            "invitation": "Reach us at {email} or {website}",
            "closing": "Thank you, and have a blessed day.",
            "subjects": ["a local service question", "following up", "closing the loop"],
            "model_instructions": "",
        }
        offer = {
            "what_you_sell": "commercial property and retail support",
            "services": {
                "cleanouts": "cleanouts and removal of old stock and fixtures",
                "routine_trash": "scheduled business trash pickup",
                "snow_removal": "commercial snow plowing and winter lot clearing",
            },
            "service_keywords": {
                "cleanouts": ["cleanout", "fixtures", "retail"],
                "routine_trash": ["trash", "pickup"],
                "snow_removal": ["snow", "plowing", "lot"],
            },
        }
        lead = {
            "id": 99,
            "name": "360 Retail Holdings LLC",
            "category": "Retail",
            "website": "https://360retail.test",
            "city": "Manistee",
            "state": "MI",
        }
        site = (
            "360 Retail Holdings LLC operates video production channels and focused retail "
            "storefront operations across local properties."
        )
        attempts = []

        def fake_qwen(*args, **kwargs):
            attempts.append(kwargs.get("system_prompt", ""))
            if len(attempts) == 1:
                return {
                    "text": (
                        "Based on your website, your retail operations could use cleanouts and "
                        "scheduled business trash pickup along with commercial snow plowing."
                    )
                }
            return {
                "text": (
                    "For 360 Retail Holdings LLC, cleanouts and removal of old stock and fixtures "
                    "could keep your retail storefront organized, scheduled business trash pickup "
                    "could handle routine waste, and commercial snow plowing and winter lot clearing "
                    "could keep your properties accessible all winter."
                )
            }

        with (
            patch.dict(llm_writer.OUTREACH_IDENTITY, {
                "business_name": "Tomey General Company",
                "from_name": "Isaiz Tomey",
                "title": "Owner",
                "tagline": "local service and repair company",
                "location": "Manistee County, Michigan",
                "phone": "",
                "email": "hello@tomeygeneral.test",
                "website": "tomeygeneral.test",
            }, clear=False),
            patch.dict(llm_writer.OUTREACH_OFFER, offer, clear=False),
            patch.dict(llm_writer.OUTREACH_TEMPLATE, template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            raw = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(raw, f"compose failed: {diag}")
            draft = __import__("json").loads(raw)
            sec0 = draft["steps"][0]["sections"]
            self.assertIn(
                "cleanouts and removal of old stock and fixtures, scheduled business trash pickup, "
                "and commercial snow plowing and winter lot clearing.",
                sec0["business_intro"],
            )
            self.assertTrue(sec0["tailored_benefit"].startswith("For 360 Retail Holdings LLC,"))
            # First attempt with redundant 'Based on your website,' was rejected and retried
            self.assertGreaterEqual(len(attempts), 4)

        # Ensure "video production" alone does not falsely trigger scrap_metal
        research = llm_writer._make_research(lead, site)
        matched_ids = [m["service_id"] for m in research["service_matches"]]
        self.assertNotIn("scrap_metal", matched_ids)



    def test_bracketed_tomey_template_locks_outer_copy_and_enforces_qwen_prefix(self):
        from sequencer import templates as seq_templates

        tomey_template = {
            "greeting": "Hi, this is Isaiz Tomey, Owner/Managing Member of Tomey General Company.",
            "business_intro": (
                "Tomey General Company is a local family-owned operations company built on "
                "honesty, hard work, and dependable local service."
            ),
            "research_intro": "",
            "invitation": "",
            "closing": (
                "Well, we thank you for your time and we hope to hear back from you soon. Have a blessed day, || "
                "Isaiz Tomey || Owner/Managing Member, Tomey General Company"
            ),
            "qwen_prefix": "At {prospect_name},",
            "subjects": ["introduction from Tomey General Company", "quick follow-up", "closing the loop"],
            "model_instructions": "Keep it brief and practical.",
        }
        lead = {
            "id": 77,
            "place_key": "place:oak-bistro-tomey",
            "name": "Oak Street Bistro",
            "category": "Restaurant and storefront",
            "address": "100 Oak St",
            "website": "https://oakstreetbistro.test",
            "fit_reason": "Busy local storefront with daily packaging waste and winter lot access",
        }
        site = (
            "Oak Street Bistro is a busy local storefront serving daily dine-in and takeout "
            "orders with packaging waste, stock storage rooms, and a customer parking lot."
        )
        prompts = []
        attempt_count = 0

        def fake_qwen(*args, **kwargs):
            nonlocal attempt_count
            attempt_count += 1
            prompts.append(kwargs.get("system_prompt", ""))
            # First attempt ignores the custom template opening prefix -> must be rejected!
            if attempt_count == 1:
                return {
                    "text": (
                        "Your storefront could use cleanouts and scheduled business trash pickup "
                        "along with commercial snow plowing for your parking lot."
                    )
                }
            return {
                "text": (
                    "At Oak Street Bistro, cleanouts could help keep your stock storage rooms "
                    "clear, scheduled business trash pickup could take daily packaging waste off "
                    "your plate, and commercial snow plowing could keep your parking lot clear in winter."
                )
            }

        with (
            patch.dict(llm_writer.OUTREACH_TEMPLATE, tomey_template, clear=False),
            patch.object(llm_writer, "complete_json", side_effect=fake_qwen),
        ):
            diag = {}
            raw = llm_writer.compose_emails(lead, site, diagnostics=diag)
            self.assertIsNotNone(raw, f"Tomey bracketed template failed: {diag}")
            draft = __import__("json").loads(raw)
            self.assertTrue(llm_writer.validate_saved_draft(lead, draft, site))
            self.assertTrue(any("Begin 'At Oak Street Bistro,'" in p for p in prompts))
            self.assertGreaterEqual(attempt_count, 4)

            sec0 = draft["steps"][0]["sections"]
            self.assertEqual(
                sec0["greeting"],
                "Hi, this is Isaiz Tomey, Owner/Managing Member of Tomey General Company.",
            )
            self.assertEqual(sec0["research_intro"], "")
            self.assertEqual(sec0["invitation"], "")
            self.assertTrue(sec0["tailored_benefit"].startswith("At Oak Street Bistro,"))
            self.assertEqual(
                sec0["closing"],
                "Well, we thank you for your time and we hope to hear back from you soon. Have a blessed day,\n"
                "Isaiz Tomey\nOwner/Managing Member, Tomey General Company",
            )
            self.assertNotIn("\n\n\n", draft["steps"][0]["body"])

            # Verify email rendering for actual SMTP delivery works cleanly
            rendered = seq_templates.render_email(
                None, 0, {**lead, "llm_emails": raw, "email_gate_status": "passed"}
            )
            self.assertIsNotNone(rendered)
            subj, plain_text, html_body = rendered
            self.assertEqual(subj, "introduction from Tomey General Company")
            self.assertIn("Owner/Managing Member of Tomey General Company.", plain_text)
            self.assertIn("At Oak Street Bistro,", plain_text)
            self.assertIn("Owner/Managing Member, Tomey General Company", plain_text)
            self.assertIn("<br>Isaiz Tomey<br>Owner/Managing Member, Tomey General Company", html_body)


    def test_section_gate_rejects_leaked_think_tag(self):
        research = {"service_matches": [{
            "service_id": "routine_trash",
            "reason": "Roofing contractors generate packaging and ordinary waste.",
        }]}
        service = [{"id": "routine_trash", "description": "scheduled business trash pickup"}]
        errors = llm_writer._section_gate_errors(
            "tailored_benefit",
            "For Baker Roofing, your roofing business could use scheduled business trash pickup. </think>",
            lead={"name": "Baker Roofing", "category": "Roofing contractor"},
            research=research, service=service,
        )
        self.assertTrue(any("thinking" in err for err in errors))


if __name__ == "__main__":
    unittest.main()
