"""공개 예제로 단계별 그림, 필수 조사, 저장과 종점의 계약을 검사한다."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import field_story, field_story_art, story_fields
from app.rule_errors import RuleError


class FrameTest(TestCase):
    def setUp(self):
        self.pack = dict(fields={'grove': dict(names={'ko': '숲'})},
                         places=[dict(mapId='grove', column=x, row=1) for x in [1, 2]])
        self.data = dict(characterStoryId='sample', lastMapId='grove', position=dict(column=1, row=1))
        self.book = dict(revision='sample', initial=[], items={'leaf': '잎'}, skills={}, decisions=[],
                         atlas=dict(start=0, places=[dict(name='입구'), dict(name='나무')]),
                         routes=[dict(choices=[], scenes=['first', 'last'])], scenes={
            'first': dict(title='나무', chapter='숲', entry='trunk', frames={
                'trunk': dict(art='tree-main', alt='나무 기둥', lines=[dict(text='줄기를 살핀다.')],
                              prompt='어느 쪽을 볼까?', options=[
                                  dict(id='again', label='기다리기', feedback='조금 더 살피자.'),
                                  dict(id='look', label='가지', next='branch'),
                                  dict(id='finish', label='기록', next='leaf', requires=['branch'])]),
                'branch': dict(art='branch-main', alt='가느다란 가지', destination=1,
                               lines=[dict(text='가지가 보인다.')], next='trunk'),
                'leaf': dict(art='branch-main', alt='가지 끝 잎', lines=[dict(text='잎을 찾았다.')], grants=['leaf']),
            }),
            'last': dict(title='길', chapter='숲', entry='exit', frames={
                'exit': dict(art='road-main', alt='숲길', lines=[dict(text='돌아간다.')]),
            }),
        })
        self.enterContext(patch.object(story_fields, 'packs', return_value={'sample': self.pack}))
        self.enterContext(patch.object(field_story, 'release', return_value=self.book))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.catalog = self.root / 'ledger/catalog/story-s.yaml'
        self.catalog.parent.mkdir(parents=True)
        rows = []
        for scene, name in [('first', 'tree'), ('first', 'branch'), ('last', 'road')]:
            path = Path('assets/story/illustrations/sample') / f'{name}-main.webp'
            (self.root / path).parent.mkdir(exist_ok=True, parents=True)
            (self.root / path).write_bytes(name.encode())
            rows.append(dict(managementId='image.backend.story.' + name, version='main', path=str(path),
                             source=dict(story='sample', scene=scene), sha256=sha256(name.encode()).hexdigest()))
        self.catalog.write_text(json.dumps(dict(registrations=rows)))
        self.lock = field_story_art.build_lock(self.root, {'sample': self.book})
        self.enterContext(patch.object(field_story_art, 'current', return_value=self.lock))

    def act(self, action, step=None):
        current = step or field_story.view(self.data)
        request = SimpleNamespace(action=action, stepRequestId=current['requestId'])
        field_story.act(None, dict(data=self.data), dict(name='grove'), request, 0, {}, begin_battle=None)
        self.data = json.loads(json.dumps(self.data))
        return field_story.view(self.data)

    def test_only_arrived_frame_exposes_its_decoration_without_changing_cached_map(self):
        node = dict(objects=[dict(id='base'), dict(id='nest', visibleDuringArt='branch-main')])
        original = deepcopy(node)
        self.assertEqual(field_story.visible_map(self.data, node)['objects'], [dict(id='base')])
        self.act('look')
        self.assertEqual(field_story.visible_map(self.data, node)['objects'], [dict(id='base')])
        self.data['position']['column'] = 2
        self.assertEqual(field_story.visible_map(self.data, node)['objects'], [dict(id='base'), dict(id='nest')])
        self.act('CONTINUE')
        self.assertEqual(field_story.visible_map(self.data, node)['objects'], [dict(id='base')])
        self.assertEqual(node, original)

    def test_text_only_preserves_actions_and_resumes_the_next_picture(self):
        frame = self.book['scenes']['first']['frames']['trunk']
        frame['picture'] = 'text-only'
        frame['lines'][0]['speaker'] = '안내인'
        with patch.object(field_story_art, 'illustration', side_effect=AssertionError):
            start = field_story.view(self.data)
            self.assertTrue(start['textOnly'])
            self.assertNotIn('illustration', start)
            self.assertIsNone(field_story.visible_art(self.data))
            self.assertEqual(start['traceLines'], [dict(actor='안내인', text='줄기를 살핀다.')])
            self.assertEqual(start['traceQuestion'], frame['prompt'])
            self.act('again')
            retry = field_story.view(deepcopy(self.data))
            self.assertTrue(retry['textOnly'])
            self.assertEqual(start['options'], retry['options'])
        travel = self.act('look')
        self.assertTrue(travel['traceTravel'])
        self.assertNotIn('textOnly', travel)
        self.data['position']['column'] = 2
        following = field_story.view(self.data)
        self.assertNotIn('textOnly', following)
        self.assertEqual(following['illustration']['alt'], '가느다란 가지')

    def test_choices_and_reconnect(self):
        start = field_story.view(self.data)
        self.assertEqual(start['illustration']['alt'], '나무 기둥')
        self.assertEqual([o['id'] for o in start['options']], ['again', 'look'])
        with self.assertRaises(RuleError):
            self.act('finish')
        self.assertNotIn('fieldStoryProgress', self.data)
        wrong = self.act('again')
        self.assertEqual(wrong['illustration'], start['illustration'])
        self.assertTrue(wrong['traceTrap'])
        before = deepcopy(self.data)
        with self.assertRaises(RuleError):
            self.act('look', start)
        self.assertEqual(before, self.data)
        away = self.act('look')
        self.assertTrue(away['traceTravel'])
        self.assertFalse(away['traceLines'] or away['options'] or away.get('illustration'))
        with self.assertRaises(RuleError):
            self.act('CONTINUE')
        self.data['position']['column'] = 2
        self.assertEqual(field_story.view(self.data)['illustration']['alt'], '가느다란 가지')
        self.assertEqual(self.act('CONTINUE')['illustration'], start['illustration'])
        leaf = self.act('finish')
        self.assertEqual(leaf['illustration']['alt'], '가지 끝 잎')
        last = self.act('CONTINUE')
        self.assertEqual(last['traceSamples'], ['잎'])
        end = self.act('CONTINUE')
        self.assertEqual(end['illustration'], last['illustration'])
        self.assertFalse(end['requestId'] or end['options'])
        self.assertEqual(end['traceJourney']['completed'], 2)
        with self.assertRaises(RuleError):
            self.act('CONTINUE', last)

    def test_wrong_or_missing_art_is_not_replaced_by_the_first_image(self):
        self.assertTrue(field_story.available('sample', self.pack['fields']))
        self.book['scenes']['first']['frames']['trunk']['art'] = 'road-main'
        with self.assertRaises(ValueError):
            field_story_art.build_lock(self.root, {'sample': self.book})
        self.assertFalse(field_story.available('sample', self.pack['fields']))
        self.assertEqual(field_story.view(self.data)['status'], 'CHECKPOINT_MISMATCH')
        self.book['scenes']['first']['frames']['trunk']['art'] = 'tree-main'
        rows = json.loads(self.catalog.read_bytes())['registrations']
        self.catalog.write_text(json.dumps(dict(registrations=rows[:-1])))
        with self.assertRaises(ValueError):
            field_story_art.build_lock(self.root, {'sample': self.book})
