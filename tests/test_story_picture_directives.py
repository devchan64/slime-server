"""공개용 가상 장면에서 선택 이력과 그림 유지, 발화별 전환을 검사한다."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import field_story, field_story_art, story_fields
from app.rule_errors import RuleError
from app.story_engine.pictures import enter_picture, stage_picture


class PictureDirectivesTest(TestCase):
    def setUp(self):
        pack = dict(fields={'field': dict(names={'ko': '마당'})},
                    places=[dict(mapId='field', column=x, row=1) for x in (1, 2)])
        self.data = dict(characterStoryId='sample', lastMapId='field', position=dict(column=1, row=1))
        self.scenes = {key: dict(title=key, chapter='마당', lines=[dict(text=key)])
                       for key in ('choice', 'east', 'west', 'join', 'later', 'end')}
        self.scenes['join'].update(picture='hold', destination=1)
        self.scenes['later'].update(picture='hold')
        routes = [dict(choices=[side], scenes=['choice', side, 'join', 'later', 'end'])
                  for side in ('east', 'west')]
        self.book = dict(revision='sample', initial=[], items={}, skills={}, decisions=['choice'],
                         atlas=dict(start=0, places=[dict(name='입구'), dict(name='합류')]),
                         routes=routes, scenes=self.scenes)
        self.bindings = {key: key + '-main' for key in self.scenes}
        lock = dict(bindings=dict(sample=self.bindings),
                    assets={key: dict(sha256='a' * 64) for key in self.bindings.values()})
        self.enterContext(patch.object(field_story_art, 'current', return_value=lock))
        self.enterContext(patch.object(story_fields, 'packs', return_value={'sample': pack}))
        self.enterContext(patch.object(field_story, 'release', return_value=self.book))

    def advance(self, index=0):
        current = field_story.view(self.data)
        request = SimpleNamespace(action=current['options'][index]['id'], stepRequestId=current['requestId'])
        field_story.act(None, dict(data=self.data), dict(name='field'), request, 0, {}, begin_battle=None)
        self.data = json.loads(json.dumps(self.data))
        return field_story.view(self.data)

    def test_each_choice_survives_travel_relogin_and_two_holds_without_revealing_next_art(self):
        initial = deepcopy(self.data)
        for index, side in enumerate(('east', 'west')):
            self.data = deepcopy(initial)
            picture = self.advance(index)['illustration']
            self.assertEqual(picture['alt'], side)
            self.assertNotIn('illustration', self.advance())
            self.data['position']['column'] = 2
            self.assertEqual(field_story.view(self.data)['illustration'], picture)
            self.assertEqual(self.advance()['illustration'], picture)
            self.assertEqual(self.advance()['illustration']['alt'], 'end')
            self.assertNotIn('heldPicture', self.data['fieldStoryProgress']['sample'])

    def test_hold_without_source_never_guesses_an_image(self):
        self.scenes['choice'].update(picture='hold')
        before = deepcopy(self.data)
        view = field_story.view(self.data)
        self.assertTrue(view['textOnly'])
        self.assertNotIn('illustration', view)
        self.assertEqual(self.data, before)

    def test_text_only_and_specific_line_picture_are_independent(self):
        self.scenes['east'].update(picture='text-only', lines=[
            dict(text='먼저 듣는다.'), dict(text='문', picture='east-main', alt='동쪽 문')])
        first = self.advance()
        self.assertTrue(first['textOnly'])
        self.assertNotIn('propImage', first['traceLines'][0])
        self.assertEqual(first['traceLines'][1]['propImage']['alt'], '동쪽 문')
        self.advance()
        self.data['position']['column'] = 2
        self.assertTrue(field_story.view(self.data)['textOnly'])

    def test_frame_hold_preserves_original_alt_and_rejects_stale_input(self):
        self.scenes['choice'] = dict(title='문', chapter='마당', entry='open', frames={
            'open': dict(lines=[dict(text='연다')], art='east-main', alt='열린 문', next='wait'),
            'wait': dict(lines=[dict(text='기다린다')], art='west-main', alt='다음 문', picture='hold'),
        })
        self.bindings['choice'] = ['east-main', 'west-main']
        old = field_story.view(self.data)
        self.assertEqual(self.advance()['illustration'], old['illustration'])
        saved = deepcopy(self.data)
        request = SimpleNamespace(action='CONTINUE', stepRequestId=old['requestId'])
        with self.assertRaises(RuleError):
            field_story.act(None, dict(data=self.data), dict(name='field'), request, 0, {}, begin_battle=None)
        self.assertEqual(self.data, saved)

    def test_unbound_art_and_empty_alt_rejected_even_in_variants(self):
        for key, alt in [('west-main', '다른 경로'), ('east-main', ' ')]:
            self.scenes['east']['variants'] = [[dict(text='문', picture=key, alt=alt)]]
            with self.assertRaises(ValueError):
                field_story_art.validate_line_bindings({'sample': self.book}, {'sample': self.bindings})

    def test_legacy_screen_keys_chain_without_changing_saved_format(self):
        saved = {}
        enter_picture(saved, 'hold', 'door')
        enter_picture(saved, 'hold', 'hold')
        self.assertEqual(saved, {'heldPicture': 'door'})
        self.assertEqual(stage_picture('hold', saved), 'door')
        enter_picture(saved, None, 'hold')
        self.assertEqual(saved, {})

    def test_trace_uses_only_selected_lines_and_keeps_its_picture_after_relogin(self):
        from app import trace_story
        scenes = {
            '01.01': dict(title='문', chapter='마당', picture='door-main', alt='닫힌 문', lines=[
                dict(text='선택 전', requiresChoice='other', picture='unknown'),
                dict(text='기다린다', picture='text-only'),
                dict(text='문을 본다', picture='door-main', alt='문 앞'),
            ], next='01.02'),
            '01.02': dict(title='다음', chapter='마당', picture='hold', lines=[dict(text='머문다')]),
        }
        lock = dict(bindings={'trace': {'01.01': 'door-main'}}, assets={'door-main': dict(sha256='b' * 64)})
        data = dict(characterStoryId='trace', traceProgress={})
        with (patch.object(trace_story, 'release', return_value=scenes),
              patch.object(trace_story, 'route', return_value=list(scenes)),
              patch.object(field_story_art, 'current', return_value=lock)):
            before = trace_story.view(data)
            self.assertEqual(len(before['traceLines']), 2)
            self.assertTrue(before['traceLines'][0]['textOnly'])
            self.assertEqual(before['traceLines'][1]['propImage']['alt'], '문 앞')
            trace_story.act(data, SimpleNamespace(action=before['action'], stepRequestId=before['requestId']), 0)
            restored = trace_story.view(json.loads(json.dumps(data)))
            self.assertEqual(restored['illustration'], before['illustration'])
            self.assertEqual(restored['sceneId'], '01.02')
