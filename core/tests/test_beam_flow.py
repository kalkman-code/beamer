import json
import base64
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from core import beam_flow, settings_sync
from core.beam_store import BeamStore


OWNER = 'AQEBAQEBAQEBAQEBAQEBAQ'
SET_ID = '00000000-0000-4000-8000-000000000001'


def ref_values(value):
    if type(value) is dict:
        for key, item in value.items():
            if key in ('$ref', '$dynamicRef'):
                yield item
            yield from ref_values(item)
    elif type(value) is list:
        for item in value:
            yield from ref_values(item)


def object_schemas(value):
    if type(value) is dict:
        if value.get('type') == 'object':
            yield value
        for item in value.values():
            yield from object_schemas(item)
    elif type(value) is list:
        for item in value:
            yield from object_schemas(item)


def flow_object(steps=None, **metadata):
    return {
        'format': 'beamer-flow',
        'version': 1,
        'name': 'Review workspace',
        'steps': steps or [{'kind': 'key', 'key': 'space'}],
        **metadata,
    }


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


class BeamFlowTests(unittest.TestCase):
    def test_parse_returns_allowlisted_plain_metadata_and_action_hash(self):
        preview = beam_flow.preview_flow(encoded(flow_object(
            creator='Ada Example', licence='CC0-1.0')))
        self.assertEqual(preview.action, {
            'version': 1, 'name': 'Review workspace', 'steps': [{'kind': 'key', 'key': 'space'}]})
        self.assertEqual(preview.creator, 'Ada Example')
        self.assertEqual(preview.licence, 'CC0-1.0')
        self.assertEqual(len(preview.content_hash), 64)
        self.assertEqual(preview.content_hash, beam_flow.preview_flow(encoded(flow_object())).content_hash)
        self.assertEqual(preview.duplicate_action_ids, ())

    def test_preview_rows_include_both_branches_without_running_steps(self):
        preview = beam_flow.preview_flow(encoded(flow_object(steps=[{
            'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation'},
            'then': [{'kind': 'beamer', 'action': 'show_action_list'}],
            'else': [{'kind': 'wait', 'milliseconds': 100}],
        }])))
        self.assertIn(((0, 'then'), 1, 'Then'), preview.rows)
        self.assertIn(((0, 'else'), 1, 'Otherwise'), preview.rows)
        self.assertIn(((0, 'then', 0), 2, 'Beamer action: Show action list'), preview.rows)

    def test_parser_rejects_duplicate_keys_nonfinite_invalid_utf8_and_trailing_data(self):
        invalid = (
            b'{"format":"beamer-flow","format":"beamer-flow"}',
            encoded(flow_object()).replace(b'"version":1', b'"version":NaN'),
            encoded(flow_object()).replace(b'"version":1', b'"version":Infinity'),
            encoded(flow_object()).replace(b'"version":1', b'"version":-Infinity'),
            encoded(flow_object(steps=[{'kind': 'wait', 'milliseconds': 1e1000}])),
            b'\xff',
            encoded(flow_object()) + b' {}',
            b'\xef\xbb\xbf' + encoded(flow_object()),
        )
        for raw in invalid:
            with self.subTest(raw=raw[:64]), self.assertRaises(beam_flow.FlowFormatError):
                beam_flow.preview_flow(raw)

    def test_parser_bounds_bytes_and_json_depth(self):
        with self.assertRaises(beam_flow.FlowFormatError):
            beam_flow.preview_flow(b' ' * (32 * 1024 + 1))
        deeply_nested = b'{"format":"beamer-flow","version":1,"name":"x","steps":[],' + b'"x":' + b'[' * 25 + b'0' + b']' * 25 + b'}'
        with self.assertRaises(beam_flow.FlowFormatError):
            beam_flow.preview_flow(deeply_nested)

    def test_parser_rejects_unknown_properties_at_each_flow_level(self):
        values = (
            flow_object(extra=True),
            flow_object(steps=[{'kind': 'key', 'key': 'space', 'grant': True}]),
            flow_object(steps=[{'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation', 'path': '/tmp'}, 'then': [], 'else': []}]),
        )
        for value in values:
            with self.subTest(value=value), self.assertRaises(beam_flow.FlowFormatError):
                beam_flow.preview_flow(encoded(value))

    def test_unknown_format_version_and_invalid_name_are_rejected_whole(self):
        for value in (
            {**flow_object(), 'format': 'beamer-layout'},
            {**flow_object(), 'version': 2},
            {**flow_object(), 'name': 'x' * 65},
        ):
            with self.subTest(value=value), self.assertRaises(beam_flow.FlowFormatError):
                beam_flow.preview_flow(encoded(value))

    def test_default_export_omits_the_entire_sensitive_flow(self):
        action = {'version': 1, 'name': 'Sensitive', 'steps': [
            {'kind': 'key', 'key': 'space'}, {'kind': 'text', 'text': 'review all accounts'},
            {'kind': 'open_url', 'url': 'https://example.org/private'}]}
        self.assertIsNone(beam_flow.export_flow(action, creator='Ada'))
        self.assertEqual(beam_flow.sensitive_review(action), (
            {'path': 'steps[1].text', 'kind': 'literal_text', 'value': 'review all accounts'},
            {'path': 'steps[2].url', 'kind': 'https_url', 'value': 'https://example.org/private'},
        ))

    def test_sensitive_content_in_either_branch_omits_the_whole_flow(self):
        action = {'version': 1, 'name': 'Branched', 'steps': [{
            'kind': 'if', 'condition': {'kind': 'machine', 'is': 'workstation'},
            'then': [{'kind': 'text', 'text': 'Private branch text'}],
            'else': [{'kind': 'beamer', 'action': 'show_action_list'}],
        }]}
        self.assertIsNone(beam_flow.export_flow(action))
        review = beam_flow.sensitive_review(action)
        self.assertEqual(review[0]['path'], 'steps[0].then[0].text')
        self.assertEqual(review[0]['value'], 'Private branch text')

    def test_explicit_sensitive_export_includes_the_whole_flow_without_rewriting_steps(self):
        action = {'version': 1, 'name': 'Sensitive', 'steps': [
            {'kind': 'key', 'key': 'space'}, {'kind': 'text', 'text': 'review all accounts'}]}
        exported = beam_flow.export_flow(action, creator='Ada', licence='CC0-1.0', include_sensitive=True)
        preview = beam_flow.preview_flow(exported)
        self.assertEqual(preview.action, action)
        self.assertEqual(preview.creator, 'Ada')
        self.assertEqual(preview.licence, 'CC0-1.0')

    def test_export_excludes_bindings_and_rejects_non_allowlisted_metadata(self):
        action = {'version': 1, 'name': 'Portable', 'steps': [
            {'kind': 'open_app', 'binding': 'editor'}]}
        exported = beam_flow.export_flow(action, creator='Ada')
        self.assertNotIn(b'bindings', exported)
        self.assertNotIn(b'path', exported)
        with self.assertRaises(beam_flow.FlowFormatError):
            beam_flow.export_flow(action, device_id='device')

    def test_preview_reports_duplicates_without_granting_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', OWNER)
            store.create_set(SET_ID, 'Personal', private=True)
            action = beam_flow.preview_flow(encoded(flow_object())).action
            store.local_put(SET_ID, str(uuid.uuid4()), 'circle', action,
                            base_revision=0, base_collection_revision=store.collection_revision)
            draft = store.owner_snapshot()['drafts'][0]
            store.approve_draft(draft['draft_id'])
            preview = beam_flow.preview_flow(encoded(flow_object()), store=store)
            self.assertEqual(preview.duplicate_action_ids, (draft['action_id'],))
            self.assertEqual(store.owner_snapshot()['actions'][0]['enabled'], True)
            self.assertEqual(store.owner_snapshot()['drafts'], [])

    def test_apply_import_creates_fresh_disabled_draft_and_preserves_existing_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', OWNER)
            store.create_set(SET_ID, 'Personal', private=True)
            existing_id = str(uuid.uuid4())
            old_action = {'version': 1, 'name': 'Existing', 'steps': [{'kind': 'key', 'key': 'a'}]}
            store.local_put(SET_ID, existing_id, 'circle', old_action,
                            base_revision=0, base_collection_revision=store.collection_revision)
            existing_draft = store.owner_snapshot()['drafts'][0]
            store.approve_draft(existing_draft['draft_id'])
            before = store.get_action(SET_ID, existing_id)
            preview = beam_flow.preview_flow(encoded(flow_object()), store=store)
            draft_id = beam_flow.apply_import(store, SET_ID, 'tick', preview)
            imported = store.get_draft(draft_id)
            self.assertNotEqual(imported['action_id'], existing_id)
            self.assertFalse(imported['enabled'])
            self.assertEqual(imported['source'], 'local')
            self.assertIsNone(imported['peer_id'])
            self.assertEqual(imported['bindings'], {})
            self.assertEqual(store.get_action(SET_ID, existing_id), before)
            self.assertEqual(len(store.owner_snapshot()['actions']), 1)

    def test_apply_import_action_id_collision_cannot_replace_live_action(self):
        with tempfile.TemporaryDirectory() as directory:
            store = BeamStore(Path(directory) / 'library.json', OWNER)
            store.create_set(SET_ID, 'Personal', private=True)
            existing_id = str(uuid.uuid4())
            action = {'version': 1, 'name': 'Existing', 'steps': [{'kind': 'key', 'key': 'a'}]}
            store.local_put(SET_ID, existing_id, 'circle', action,
                            base_revision=0, base_collection_revision=store.collection_revision)
            draft = store.owner_snapshot()['drafts'][0]
            store.approve_draft(draft['draft_id'])
            pending_id = str(uuid.uuid4())
            pending_action = {'version': 1, 'name': 'Pending', 'steps': [{'kind': 'key', 'key': 'b'}]}
            store.local_put(SET_ID, pending_id, 'tick', pending_action,
                            base_revision=0, base_collection_revision=store.collection_revision)
            before_action = store.get_action(SET_ID, existing_id)
            before_drafts = store.owner_snapshot()['drafts']
            preview = beam_flow.preview_flow(encoded(flow_object()))
            for collision in (existing_id, pending_id):
                with self.subTest(collision=collision):
                    with patch('core.beam_flow.uuid.uuid4', return_value=uuid.UUID(collision)):
                        with self.assertRaises(beam_flow.FlowFormatError):
                            beam_flow.apply_import(store, SET_ID, 'w', preview)
            self.assertEqual(store.get_action(SET_ID, existing_id), before_action)
            self.assertEqual(store.owner_snapshot()['drafts'], before_drafts)

    def test_layout_state_parser_rejects_a_flow_envelope(self):
        self.assertIsNone(settings_sync.read_layout_state(flow_object()))

    def test_bundled_schema_is_local_and_has_no_external_references(self):
        schema = beam_flow.schema()
        self.assertEqual(schema['properties']['format']['const'], 'beamer-flow')
        self.assertEqual(schema['properties']['version']['const'], 1)
        self.assertTrue(all(ref.startswith('#/$defs/') for ref in ref_values(schema)))
        self.assertTrue(all(value.get('additionalProperties') is False for value in object_schemas(schema)))
        self.assertIn('semantic validator', schema['description'])
        self.assertEqual(schema['$defs']['key']['properties']['key']['$ref'], '#/$defs/keyName')
        self.assertTrue(schema['$defs']['httpsUrl']['pattern'].startswith('^https://'))
        self.assertEqual((schema['$defs']['coordinate']['minimum'], schema['$defs']['coordinate']['maximum']),
                         (-1000000, 1000000))

    def test_neutral_vectors_are_accepted_or_rejected_as_marked(self):
        path = Path(__file__).resolve().parents[2] / 'tools' / 'beam_flow_vectors.json'
        vectors = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual((vectors['format'], vectors['version']), ('beamer-flow-vectors', 1))
        for case in vectors['cases']:
            with self.subTest(vector=case['id']):
                if 'raw_base64' in case:
                    raw = base64.b64decode(case['raw_base64'], validate=True)
                    self.assertFalse(case['valid'])
                    with self.assertRaises(beam_flow.FlowFormatError):
                        beam_flow.preview_flow(raw)
                elif case['valid']:
                    preview = beam_flow.preview_flow(encoded(case['flow']))
                    self.assertIsInstance(preview, beam_flow.FlowImportPreview)
                    self.assertEqual(preview.content_hash, case['content_hash'])
                else:
                    with self.assertRaises(beam_flow.FlowFormatError):
                        beam_flow.preview_flow(encoded(case['flow']))


if __name__ == '__main__':
    unittest.main()
