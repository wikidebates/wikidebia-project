import importlib.util
import json
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "wikidebia_graph_extract.py"
spec = importlib.util.spec_from_file_location("graphmod", MODULE_PATH)
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


class FakeClient:
    def __init__(self, pages, aliases=None):
        self.pages = pages
        self.aliases = aliases or {}

    def fetch(self, title):
        canonical = self.aliases.get(title, title)
        if canonical not in self.pages:
            raise mod.PageMissingError(title)
        return mod.PageRecord(
            requested_title=title,
            canonical_title=canonical,
            text=self.pages[canonical],
            url=f"https://example.test/wiki/{canonical}",
            revision_id=1,
        )


class BatchTrackingClient(FakeClient):
    def __init__(self, pages, aliases=None):
        super().__init__(pages, aliases)
        self.batches = []

    def fetch_many(self, titles):
        self.batches.append(tuple(titles))
        records = {}
        for title in titles:
            try:
                records[title] = self.fetch(title)
            except mod.PageMissingError:
                pass
        return records


class ParserTests(unittest.TestCase):
    def test_nested_debate_templates(self):
        text = """{{Débat
|arguments-pour={{Argument pour|page=A|titre-affiché=A prouve P}}{{Argument pour|page=B}}
|arguments-contre={{Argument contre|page=C}}
}}"""
        parsed = mod.parse_debate_wikitext(text)
        self.assertEqual([x.page for x in parsed.pro], ["A", "B"])
        self.assertEqual([x.page for x in parsed.con], ["C"])
        self.assertEqual(parsed.pro[0].displayed_title, "A prouve P")

    def test_debate_existing_english_translation_is_detected(self):
        parsed = mod.parse_debate_wikitext(
            """{{Débat
|arguments-pour={{Argument pour|page=A}}
|arguments-contre=
|interlangue={{Lien interlangue|langue=en|page=Existing English debate}}
}}"""
        )
        self.assertEqual(parsed.existing_english_title, "Existing English debate")

    def test_frontier_discards_relations(self):
        text = """{{Argument
|débat-dédié=[[Débat sous-jacent]]
|justifications={{Justification|page=X}}
|objections={{Objection|page=Y}}
}}"""
        parsed = mod.parse_argument_wikitext(text)
        self.assertEqual(parsed.detailed_debate, "Débat sous-jacent")
        self.assertEqual(parsed.justifications, [])
        self.assertEqual(parsed.objections, [])
        self.assertEqual(parsed.ignored_relations_at_frontier, 2)
        self.assertFalse(parsed.warnings)

    def test_existing_english_translation_discards_relations(self):
        text = """{{Argument
|justifications={{Justification|page=X}}
|objections={{Objection|page=Y}}
|interlangue={{Lien interlangue|langue=en|page=Existing English argument}}
}}"""
        parsed = mod.parse_argument_wikitext(text)
        self.assertEqual(parsed.existing_english_title, "Existing English argument")
        self.assertEqual(parsed.justifications, [])
        self.assertEqual(parsed.objections, [])
        self.assertEqual(parsed.ignored_relations_at_existing_english_translation, 2)

    def test_non_english_interlanguage_link_is_not_a_translation_frontier(self):
        text = """{{Argument
|justifications={{Justification|page=X}}
|interlangue={{Lien interlangue|langue=de|page=Deutsches Argument}}
}}"""
        parsed = mod.parse_argument_wikitext(text)
        self.assertEqual(parsed.existing_english_title, "")
        self.assertEqual([entry.page for entry in parsed.justifications], ["X"])


class CrawlTests(unittest.TestCase):
    def test_pages_are_fetched_once_per_depth_frontier(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}{{Argument pour|page=B}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=C}}|objections=}}",
            "B": "{{Argument|justifications={{Justification|page=D}}|objections=}}",
            "C": "{{Argument|justifications=|objections=}}",
            "D": "{{Argument|justifications=|objections=}}",
        }
        client = BatchTrackingClient(pages)

        result = mod.crawl_graph(client, debate_title="Débat test", progress_every=0)

        self.assertEqual(set(result.parsed_arguments), {"A", "B", "C", "D"})
        self.assertEqual([batch for batch in client.batches if batch], [("A", "B"), ("C", "D")])

    def test_missing_pages_retain_parent_relation_and_depth(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=Racine absente}}|arguments-contre={{Argument contre|page=A}}}}",
            "A": "{{Argument|justifications={{Justification|page=Enfant absent}}|objections=}}",
        }

        result = mod.crawl_graph(
            BatchTrackingClient(pages),
            debate_title="Débat test",
            allow_missing=True,
            progress_every=0,
        )
        graph = mod.analyze_graph(result)

        self.assertEqual(result.missing_pages, ["Enfant absent", "Racine absente"])
        self.assertEqual(
            result.missing_page_provenance,
            [
                {
                    "page": "Racine absente",
                    "parent": "Débat test",
                    "relation": "argument_pour",
                    "profondeur_en_aretes": 0,
                },
                {
                    "page": "Enfant absent",
                    "parent": "A",
                    "relation": "justification",
                    "profondeur_en_aretes": 1,
                },
            ],
        )
        self.assertEqual(graph["provenance_pages_manquantes"], result.missing_page_provenance)
        provenance_check = next(
            check for check in mod.audit_graph(graph)
            if check["contrôle"] == "provenance des pages manquantes"
        )
        self.assertTrue(provenance_check["ok"])
        with self.assertRaisesRegex(
            RuntimeError,
            r"Racine absente <- Débat test \(argument_pour, profondeur 0\)",
        ):
            mod.crawl_graph(
                BatchTrackingClient(pages),
                debate_title="Débat test",
                allow_missing=False,
                progress_every=0,
            )

    def test_existing_english_debate_stops_before_argument_crawl(self):
        pages = {
            "Débat test": """{{Débat
|arguments-pour={{Argument pour|page=A}}
|arguments-contre=
|interlangue={{Lien interlangue|langue=en|page=Existing debate}}
}}""",
        }
        result = mod.crawl_graph(
            FakeClient(pages),
            debate_title="Débat test",
            english_client=FakeClient({"Canonical debate": "{{Debate}}"}, aliases={"Existing debate": "Canonical debate"}),
            progress_every=0,
        )
        graph = mod.analyze_graph(result)
        self.assertEqual(result.existing_english_debate_title, "Canonical debate")
        self.assertEqual(result.parsed_arguments, {})
        self.assertEqual(graph["metadata"]["traduction_du_débat_requise"], False)
        self.assertEqual(graph["metadata"]["pages_arguments_a_traduire"], 0)
        self.assertTrue(all(check["ok"] for check in mod.audit_graph(graph)))

    def test_existing_english_translation_keeps_incoming_link_and_stops_subtree(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": """{{Argument
|justifications={{Justification|page=C}}
|objections=
|interlangue={{Lien interlangue|langue=en|page=Existing B}}
}}""",
        }
        result = mod.crawl_graph(
            FakeClient(pages),
            debate_title="Débat test",
            english_client=FakeClient({"Existing B": "{{Argument}}"}),
            progress_every=0,
        )
        graph = mod.analyze_graph(result)
        self.assertEqual(set(result.parsed_arguments), {"A", "B"})
        self.assertEqual([(edge.source, edge.target) for edge in result.relations], [("A", "B")])
        self.assertEqual(result.existing_english_translation_frontiers, {"B": "Existing B"})
        b = next(row for row in graph["noeuds"] if row["titre"] == "B")
        self.assertEqual(b["statut"], "frontière_traduction_anglaise_existante")
        self.assertEqual(b["traduction_anglaise_existante"], "Existing B")
        self.assertFalse(b["traduction_anglaise_requise"])
        self.assertEqual(b["relations_locales_ignorees_traduction_anglaise"], 1)
        self.assertEqual(
            graph["metadata"]["frontières_traduction_anglaise_existante"],
            {"B": "Existing B"},
        )
        self.assertEqual(
            graph["metadata"]["relations_locales_ignorees_traductions_anglaises_existantes"],
            1,
        )
        self.assertEqual(graph["metadata"]["pages_arguments_a_traduire"], 1)
        self.assertTrue(all(check["ok"] for check in mod.audit_graph(graph)))

    def test_missing_english_target_does_not_stop_french_subtree(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": """{{Argument
|justifications={{Justification|page=B}}
|interlangue={{Lien interlangue|langue=en|page=Missing English page}}
}}""",
            "B": "{{Argument|justifications=|objections=}}",
        }
        result = mod.crawl_graph(
            FakeClient(pages),
            debate_title="Débat test",
            english_client=FakeClient({}),
            progress_every=0,
        )
        self.assertEqual(set(result.parsed_arguments), {"A", "B"})
        self.assertEqual(result.existing_english_translation_frontiers, {})
        self.assertTrue(any("cible anglaise inexistante" in warning for warning in result.warnings))

    def test_existing_english_translation_frontier_can_be_disabled_for_diagnostics(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": """{{Argument
|justifications={{Justification|page=B}}
|interlangue={{Lien interlangue|langue=en|page=Existing A}}
}}""",
            "B": "{{Argument|justifications=|objections=}}",
        }
        result = mod.crawl_graph(
            FakeClient(pages),
            debate_title="Débat test",
            stop_on_existing_english_translation=False,
            progress_every=0,
        )
        self.assertEqual(set(result.parsed_arguments), {"A", "B"})
        self.assertEqual([(edge.source, edge.target) for edge in result.relations], [("A", "B")])

    def test_full_crawl_keeps_english_revisions_and_dedicated_boundary(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|interlangue={{Lien interlangue|langue=en|page=Existing debate}}}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|interlangue={{Lien interlangue|langue=en|page=Existing A}}}}",
            "B": "{{Argument|débat-dédié=Débat spécialisé|justifications={{Justification|page=C}}}}",
        }
        english_pages = {
            "Canonical debate": "{{Debate|topic=Example}}",
            "Canonical A": "{{Argument|summary=Existing translation}}",
        }
        result = mod.crawl_graph(
            FakeClient(pages),
            debate_title="Débat test",
            english_client=FakeClient(english_pages, aliases={
                "Existing debate": "Canonical debate", "Existing A": "Canonical A",
            }),
            stop_on_existing_english_translation=False,
            progress_every=0,
        )
        graph = mod.analyze_graph(result)
        self.assertEqual(set(result.parsed_arguments), {"A", "B"})
        self.assertEqual([(edge.source, edge.target) for edge in result.relations], [("A", "B")])
        self.assertEqual(result.existing_english_debate_title, "Canonical debate")
        self.assertFalse(graph["metadata"]["traduction_du_débat_requise"])
        self.assertEqual(graph["metadata"]["pages_arguments_a_traduire"], 1)
        self.assertEqual(set(result.existing_english_page_records), {"Débat test", "A"})
        self.assertTrue(all(check["ok"] for check in mod.audit_graph(graph)))

        with tempfile.TemporaryDirectory() as directory:
            paths = mod.write_outputs(
                graph, result, output_dir=Path(directory),
                slug="debat_test", extraction_date="2026-12-06",
            )
            manifest_path = paths["snapshot_manifest"]
            snapshot = json.loads(manifest_path.read_text(encoding="utf-8"))
            rows = {row["fr_title"]: row for row in snapshot["existing_english_pages"]}
            self.assertEqual(rows["A"]["canonical_title"], "Canonical A")
            self.assertEqual(rows["A"]["revision_id"], 1)
            self.assertEqual(
                (manifest_path.parent / rows["A"]["relative_path"]).read_text(encoding="utf-8"),
                english_pages["Canonical A"],
            )
            self.assertEqual(json.loads(paths["manifest"].read_text())["audit_status"], "passed")

    def test_max_depth_limits_traversal_and_counts_arguments_by_level(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|justifications={{Justification|page=C}}|objections=}}",
            "C": "{{Argument|justifications={{Justification|page=D}}|objections=}}",
        }
        result = mod.crawl_graph(
            FakeClient(pages),
            debate_title="Débat test",
            max_depth=1,
            progress_every=0,
        )
        graph = mod.analyze_graph(result)
        self.assertEqual(set(result.parsed_arguments), {"A", "B"})
        self.assertEqual([(edge.source, edge.target) for edge in result.relations], [("A", "B")])
        self.assertEqual(result.depth_frontiers, {"B": 1})
        self.assertEqual(graph["metadata"]["arguments_par_niveau"], {1: 1, 2: 1})
        self.assertEqual(graph["metadata"]["limite_profondeur"], 1)
        self.assertEqual(graph["metadata"]["relations_ignorees_limite_profondeur"], 1)
        b = next(row for row in graph["noeuds"] if row["titre"] == "B")
        self.assertEqual(b["statut"], "frontière_profondeur")

    def test_default_depth_remains_unbounded(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|justifications={{Justification|page=C}}|objections=}}",
            "C": "{{Argument|justifications=|objections=}}",
        }
        result = mod.crawl_graph(FakeClient(pages), debate_title="Débat test", progress_every=0)
        graph = mod.analyze_graph(result)
        self.assertEqual(set(result.parsed_arguments), {"A", "B", "C"})
        self.assertIsNone(graph["metadata"]["limite_profondeur"])
        self.assertEqual(graph["metadata"]["arguments_par_niveau"], {1: 1, 2: 1, 3: 1})

    def test_recursive_graph_reuse_and_redirect(self):
        pages = {
            "Débat test": """{{Débat
|arguments-pour={{Argument pour|page=A}}
|arguments-contre={{Argument contre|page=B}}
}}""",
            "A": """{{Argument
|justifications={{Justification|page=Alias C}}
|objections={{Objection|page=B}}
}}""",
            "B": "{{Argument|justifications=|objections=}}",
            "C": """{{Argument
|débat détaillé=Débat C
|justifications={{Justification|page=X}}
|objections=
}}""",
        }
        client = FakeClient(pages, aliases={"Alias C": "C"})
        result = mod.crawl_graph(client, debate_title="Débat test", progress_every=0)
        graph = mod.analyze_graph(result)
        meta = graph["metadata"]
        self.assertEqual(meta["pages_arguments_uniques"], 3)
        self.assertEqual(meta["relations_uniques"], 2)
        self.assertEqual(meta["pages_uniques_par_niveau_minimal"], {1: 2, 2: 1})
        self.assertEqual(meta["occurrences_par_niveau"], {1: 2, 2: 2})
        self.assertEqual(meta["frontières_débat_détaillé"], {"C": "Débat C"})
        self.assertEqual(meta["niveau_minimal_maximal_pages_uniques"], 2)
        self.assertEqual(meta["niveau_maximal_occurrences"], 2)
        self.assertEqual(meta["profondeur_maximale_en_aretes"], 1)
        self.assertEqual(meta["occurrences_reutilisees_par_niveau"], {2: 1})
        self.assertEqual(meta["pages_sans_sortie_dans_graphe_extrait"], 2)
        self.assertEqual(meta["pages_terminales_reelles"], 1)
        self.assertEqual(meta["relations_locales_ignorees_aux_frontières"], 1)
        self.assertEqual(meta["avertissements"], 0)
        self.assertEqual(meta["informations_frontières"], 1)
        b = next(row for row in graph["noeuds"] if row["titre"] == "B")
        self.assertEqual(b["occurrences_totales"], 2)
        self.assertEqual(b["niveau_minimal"], 1)
        self.assertEqual(b["profondeur_minimale_en_aretes"], 0)


    def test_levels_and_edge_depth_are_not_confused(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|justifications={{Justification|page=C}}|objections=}}",
            "C": "{{Argument|justifications=|objections=}}",
        }
        graph = mod.analyze_graph(
            mod.crawl_graph(FakeClient(pages), debate_title="Débat test", progress_every=0)
        )
        meta = graph["metadata"]
        self.assertEqual(meta["niveau_minimal_maximal_pages_uniques"], 3)
        self.assertEqual(meta["niveau_maximal_occurrences"], 3)
        self.assertEqual(meta["profondeur_maximale_en_aretes"], 2)
        c = next(row for row in graph["noeuds"] if row["titre"] == "C")
        self.assertEqual(c["niveau_minimal"], 3)
        self.assertEqual(c["profondeur_minimale_en_aretes"], 2)
        self.assertTrue(all(check["ok"] for check in mod.audit_graph(graph)))

    def test_legacy_metric_aliases_keep_100_semantics(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|débat détaillé=Débat spécialisé|justifications={{Justification|page=C}}|objections=}}",
        }
        graph = mod.analyze_graph(
            mod.crawl_graph(FakeClient(pages), debate_title="Débat test", progress_every=0)
        )
        meta = graph["metadata"]
        # Nouveaux champs : profondeur réelle en arêtes.
        self.assertEqual(meta["niveau_minimal_maximal_pages_uniques"], 2)
        self.assertEqual(meta["niveau_maximal_occurrences"], 2)
        self.assertEqual(meta["profondeur_maximale_en_aretes"], 1)
        self.assertEqual(meta["pages_terminales_reelles"], 0)
        self.assertEqual(meta["pages_sans_sortie_dans_graphe_extrait"], 1)
        # Alias historiques 1.0.0 : anciens niveaux et pages sans sortie.
        self.assertEqual(meta["profondeur_maximale"], 2)
        self.assertEqual(meta["pages_terminales"], 1)
        a = next(row for row in graph["noeuds"] if row["titre"] == "A")
        b = next(row for row in graph["noeuds"] if row["titre"] == "B")
        self.assertEqual(a["profondeur_minimale"], 1)
        self.assertEqual(a["profondeur_minimale_en_aretes"], 0)
        self.assertEqual(b["profondeur_minimale"], 2)
        self.assertEqual(b["profondeur_minimale_en_aretes"], 1)
        self.assertEqual(b["occurrences_par_profondeur"], {2: 1})
        self.assertEqual(b["occurrences_par_profondeur_en_aretes"], {1: 1})
        relation = graph["relations"][0]
        self.assertEqual(relation["profondeur_source_minimale"], 1)
        self.assertEqual(relation["profondeur_source_minimale_en_aretes"], 0)
        branch = graph["branches_niveau_1"][0]
        self.assertEqual(branch["profondeur_maximale"], 2)
        self.assertEqual(branch["profondeur_maximale_en_aretes"], 1)

    def test_snapshot_and_package_are_complete(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|justifications=|objections=}}",
        }
        result = mod.crawl_graph(FakeClient(pages), debate_title="Débat test", progress_every=0)
        graph = mod.analyze_graph(result)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            paths = mod.write_outputs(
                graph, result, output_dir=output, slug="debat_test", extraction_date="2026-08-03"
            )
            snapshot = json.loads(paths["snapshot_manifest"].read_text(encoding="utf-8"))
            self.assertEqual(snapshot["counts"], {"debate_pages": 1, "argument_pages": 2, "total_pages": 3})
            self.assertEqual(len(snapshot["arguments"]), 2)
            package = json.loads(paths["manifest"].read_text(encoding="utf-8"))
            self.assertEqual(package["audit_status"], "passed")
            self.assertGreater(package["declared_file_count"], 6)
            with zipfile.ZipFile(paths["zip"]) as archive:
                names = set(archive.namelist())
            self.assertIn("snapshot/snapshot_manifest.json", names)
            self.assertIn("snapshot/pages/debate.wiki", names)

    def test_report_separates_depth_levels_and_frontier_information(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|débat détaillé=Débat spécialisé|justifications={{Justification|page=B}}|objections=}}",
        }
        result = mod.crawl_graph(FakeClient(pages), debate_title="Débat test", progress_every=0)
        graph = mod.analyze_graph(result)
        with tempfile.TemporaryDirectory() as directory:
            paths = mod.write_outputs(
                graph,
                result,
                output_dir=Path(directory),
                slug="debat_test",
                extraction_date="2026-08-04",
            )
            report = paths["report"].read_text(encoding="utf-8")
        self.assertIn("Niveau maximal d’une occurrence", report)
        self.assertIn("Profondeur maximale en nombre d’arêtes", report)
        self.assertIn("## Informations sur les frontières", report)
        self.assertIn("1 relation(s) locale(s) non suivie(s)", report)
        self.assertIn("## Avertissements réels", report)
        self.assertNotIn("Frontière débat détaillé", report)

    def test_report_exposes_depth_frontiers_and_argument_counts(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|justifications={{Justification|page=C}}|objections=}}",
            "C": "{{Argument|justifications=|objections=}}",
        }
        result = mod.crawl_graph(
            FakeClient(pages), debate_title="Débat test", max_depth=1, progress_every=0
        )
        graph = mod.analyze_graph(result)
        with tempfile.TemporaryDirectory() as directory:
            paths = mod.write_outputs(
                graph,
                result,
                output_dir=Path(directory),
                slug="debat_test",
                extraction_date="2026-10-24",
            )
            report = paths["report"].read_text(encoding="utf-8")
        self.assertIn("### Nombre d’arguments par niveau", report)
        self.assertIn("## Frontières de profondeur", report)
        self.assertIn("Limite demandée : **1 arête(s)**", report)
        self.assertIn("Relations vers le niveau suivant non suivies : **1**", report)

    def test_cache_is_reusable(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = mod.JsonPageCache(Path(directory))
            record = mod.PageRecord(
                requested_title="Alias", canonical_title="A", text="texte", revision_id=7
            )
            cache.put(record)
            self.assertEqual(cache.get("Alias").canonical_title, "A")
            self.assertEqual(cache.get("A").revision_id, 7)

    def test_cycle_is_reported(self):
        pages = {
            "Débat test": "{{Débat|arguments-pour={{Argument pour|page=A}}|arguments-contre=}}",
            "A": "{{Argument|justifications={{Justification|page=B}}|objections=}}",
            "B": "{{Argument|justifications={{Justification|page=A}}|objections=}}",
        }
        graph = mod.analyze_graph(
            mod.crawl_graph(FakeClient(pages), debate_title="Débat test", progress_every=0)
        )
        self.assertFalse(graph["metadata"]["graphe_sans_cycle"])
        self.assertTrue(graph["metadata"]["nœuds_dans_cycles"])



class DedicatedDebateCliRegressionTests(unittest.TestCase):
    def test_parser_uses_dedicated_destination_for_new_and_legacy_option_names(self):
        for option in (
            "--follow-local-relations-at-dedicated-debate",
            "--follow-local-relations-at-detailed-debate",
        ):
            args = mod.build_parser().parse_args(["--debate", "Débat test", option])
            self.assertTrue(args.follow_local_relations_at_dedicated_debate)
            self.assertFalse(hasattr(args, "follow_local_relations_at_detailed_debate"))

    def test_parser_accepts_max_depth(self):
        args = mod.build_parser().parse_args(["--debate", "Débat test", "--max-depth", "4"])
        self.assertEqual(args.max_depth, 4)

    def test_parser_can_follow_existing_english_translation_for_diagnostics(self):
        args = mod.build_parser().parse_args(
            [
                "--debate",
                "Débat test",
                "--follow-local-relations-at-existing-english-translation",
            ]
        )
        self.assertTrue(args.follow_local_relations_at_existing_english_translation)

if __name__ == "__main__":
    unittest.main()


class SafetyTests(unittest.TestCase):
    def test_pywikibot_backend_preloads_uncached_titles_in_one_group(self):
        pages = {
            "A": "{{Argument|justifications=|objections=}}",
            "B": "{{Argument|justifications=|objections=}}",
        }

        class FakePage:
            def __init__(self, _site, title):
                self._title = title
                self.latest_revision = types.SimpleNamespace(revid=7, timestamp=None)

            def exists(self):
                return self._title in pages

            def isRedirectPage(self):
                return False

            def title(self, **_kwargs):
                return self._title

            def get(self, **_kwargs):
                return pages[self._title]

            def full_url(self):
                return f"https://example.test/wiki/{self._title}"

        class FakeSite:
            def __init__(self):
                self.preload_calls = []

            def preloadpages(self, page_list, **kwargs):
                self.preload_calls.append((tuple(page._title for page in page_list), kwargs))
                yield from page_list

        with tempfile.TemporaryDirectory() as directory:
            site = FakeSite()
            client = mod.PywikibotPageClient(
                family="wikidebates",
                lang="fr",
                family_file=None,
                pywikibot_dir=None,
                cache=mod.JsonPageCache(Path(directory) / "cache"),
            )
            client._site = site
            client._pywikibot = types.SimpleNamespace(Page=FakePage)

            records = client.fetch_many(["A", "B", "Missing"])
            cached = client.fetch_many(["A", "B"])

        self.assertEqual(set(records), {"A", "B"})
        self.assertEqual(set(cached), {"A", "B"})
        self.assertEqual(len(site.preload_calls), 1)
        self.assertEqual(site.preload_calls[0][0], ("A", "B", "Missing"))
        self.assertEqual(site.preload_calls[0][1]["groupsize"], 50)

    def test_extractor_contains_no_pywikibot_write_call(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        forbidden = ("page.save(", "page.put(", "page.delete(", "page.move(", "editpage(", "submit(")
        self.assertFalse([token for token in forbidden if token in source])

    def test_anonymous_read_does_not_require_user_config(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = mod.JsonPageCache(Path(directory) / "cache")
            client = mod.PywikibotPageClient(
                family="wikidebates",
                lang="fr",
                family_file=None,
                pywikibot_dir=Path(directory) / "private",
                cache=cache,
                login=False,
            )
            self.assertFalse(client.login)

    def test_cloudflare_access_header_is_configured_before_site_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            config = types.SimpleNamespace(extra_headers={}, family_files={})
            fake = types.SimpleNamespace(
                config=config,
                Site=lambda **_kwargs: types.SimpleNamespace(),
            )
            cache = mod.JsonPageCache(Path(directory) / "cache")
            client = mod.PywikibotPageClient(
                family="wikidebates",
                lang="fr",
                family_file=None,
                pywikibot_dir=None,
                cache=cache,
                login=False,
            )
            with mock.patch.dict(sys.modules, {"pywikibot": fake}), mock.patch.dict(
                "os.environ", {"WIKIDEBIA_API_TOKEN": "test-access-token"}, clear=False,
            ):
                client._open()
            self.assertEqual(
                config.extra_headers["x-wikidebia-access"], "test-access-token",
            )

    def test_managed_login_does_not_require_server_user_config(self):
        captured = {}

        class FakeLoginManager:
            def __init__(self, *args, **kwargs):
                captured["password"] = kwargs.get("password")
                self.login_name = None

        class FakeSite:
            def login(self):
                manager = fake.login.ClientLoginManager()
                captured["login_name"] = manager.login_name

        config = types.SimpleNamespace(
            extra_headers={}, family_files={}, usernames={"wikidebates": {}},
        )
        fake = types.SimpleNamespace(
            config=config,
            login=types.SimpleNamespace(ClientLoginManager=FakeLoginManager),
            Site=lambda **_kwargs: FakeSite(),
        )
        with tempfile.TemporaryDirectory() as directory:
            client = mod.PywikibotPageClient(
                family="wikidebates", lang="fr", family_file=None,
                pywikibot_dir=Path(directory) / "private",
                cache=mod.JsonPageCache(Path(directory) / "cache"), login=True,
            )
            with mock.patch.dict(sys.modules, {"pywikibot": fake}), mock.patch.dict(
                "os.environ",
                {
                    "WIKIDEBIA_FR_BOT_USERNAME": "ChatGPT@Codex-FR",
                    "WIKIDEBIA_FR_BOT_PASSWORD": "managed-password",
                },
                clear=False,
            ):
                client._open()

        self.assertEqual(config.usernames["wikidebates"]["fr"], "ChatGPT")
        self.assertEqual(captured, {
            "password": "managed-password", "login_name": "ChatGPT@Codex-FR",
        })
        self.assertIs(fake.login.ClientLoginManager, FakeLoginManager)


def test_page_lookup_preserves_literal_apostrophes_in_relation_targets():
    child = "Courtois collabore à ''un journal''"
    client = BatchTrackingClient({
        "Débat": "{{Débat|arguments-pour={{Argument pour|page=Parent}}}}",
        "Parent": "{{Argument|objections={{Objection|page=" + child
                  + "|titre-affiché=Courtois collabore à ''un journal''}}}}",
        child: "{{Argument|résumé=Un argument publié}}",
    })
    result = mod.crawl_graph(client, debate_title="Débat")
    assert result.missing_pages == []
    assert any(child in batch for batch in client.batches)
    assert result.relations[0].target == child
    assert result.relations[0].displayed_titles == {"Courtois collabore à un journal"}
