"""The read-only get_detail_clip_identity command, with explicit Live fakes; never contacts Live."""
import sys
import types
from unittest.mock import MagicMock

import pytest

_framework = types.ModuleType('_Framework.ControlSurface')
_framework.ControlSurface = type('ControlSurface', (), {})
sys.modules.setdefault('_Framework', types.ModuleType('_Framework'))
sys.modules.setdefault('_Framework.ControlSurface', _framework)
_mock_mcp = MagicMock()
_mock_mcp.FastMCP.return_value.tool.return_value = lambda fn: fn
sys.modules.setdefault('mcp', MagicMock())
sys.modules.setdefault('mcp.server', MagicMock())
sys.modules.setdefault('mcp.server.fastmcp', _mock_mcp)

from AbletonMCP_Remote_Script import MAIN_THREAD_COMMANDS, AbletonMCP  # noqa: E402


class Clip:
    def __init__(self, name, start=0., end=4., take_lane=True):
        self.name = name
        self.start_time = start
        self.end_time = end
        if take_lane is not None:
            self.is_take_lane_clip = take_lane


class Wrapper:
    """What Live hands out: a new object per read that compares equal to the same Live object."""
    def __init__(self, clip):
        self.clip = clip

    def __getattr__(self, name):
        return getattr(self.clip, name)

    def __eq__(self, other):
        return getattr(other, 'clip', other) is self.clip

    def __hash__(self):
        return id(self.clip)


class Lane:
    def __init__(self, name, clips=()):
        self.name = name
        self.arrangement_clips = list(clips)


class Track:
    def __init__(self, name, lanes=(), main=()):
        self.name = name
        self.take_lanes = list(lanes)
        self.arrangement_clips = list(main)


def build(detail, tracks):
    obj = AbletonMCP.__new__(AbletonMCP)
    obj._song = types.SimpleNamespace(
        tracks=tracks, return_tracks=[], view=types.SimpleNamespace(detail_clip=detail))
    obj.log_message = MagicMock()
    obj.schedule_message = MagicMock(side_effect=lambda _, fn: fn())
    return obj


def identity(script):
    reply = script._process_command({'type': 'get_detail_clip_identity', 'params': {}})
    assert reply['status'] == 'success', reply
    return reply['result']


def test_no_detail_clip():
    result = identity(build(None, [Track('A')]))
    assert result['has_detail_clip'] is False
    assert result['is_take_lane_clip'] is False
    assert result['found'] is False


def test_main_lane_clip_is_not_a_take_lane_clip():
    main = Clip('Main', take_lane=False)
    result = identity(build(main, [Track('A', [Lane('L', [Clip('Main')])], [main])]))
    assert result['has_detail_clip'] is True
    assert result['is_take_lane_clip'] is False
    assert result['found'] is False
    assert result['track_index'] is None
    assert result['name'] == 'Main'


def test_older_live_without_the_flag_is_not_a_take_lane_clip():
    clip = Clip('Old', take_lane=None)
    result = identity(build(clip, [Track('A', [Lane('L', [clip])])]))
    assert result['is_take_lane_clip'] is False
    assert result['found'] is False


def test_names_track_lane_and_clip_by_identity():
    target = Clip('Target', 8., 12.)
    tracks = [Track('A', [Lane('X', [Clip('Target', 8., 12.)])]),
              Track('B', [Lane('X', [Clip('Other')]), Lane('Y', [Clip('Other'), target])])]
    result = identity(build(target, tracks))
    assert (result['track_index'], result['lane_index'], result['clip_index']) == (1, 1, 1)
    assert result['found'] is True and result['matches'] == 1
    assert (result['name'], result['start'], result['end']) == ('Target', 8., 12.)


def test_identical_copies_in_same_named_lanes_are_told_apart():
    copies = [Clip('Dup', 0., 4.) for _ in range(3)]
    tracks = [Track('A', [Lane('Lane', [c]) for c in copies])]
    for lane_index, copy in enumerate(copies):
        result = identity(build(copy, tracks))
        assert (result['track_index'], result['lane_index'], result['clip_index']) == (
            0, lane_index, 0), lane_index


def test_unnamed_clips_in_one_lane_are_told_apart():
    first, second = Clip('', 0., 4.), Clip('', 8., 12.)
    tracks = [Track('A', [Lane('Lane', [first, second])])]
    assert identity(build(second, tracks))['clip_index'] == 1
    assert identity(build(first, tracks))['clip_index'] == 0


def test_a_wrapper_that_compares_equal_is_found():
    clip = Clip('Dup')
    other = Clip('Dup')
    tracks = [Track('A', [Lane('Lane', [other]), Lane('Lane', [clip])])]
    result = identity(build(Wrapper(clip), tracks))
    assert (result['lane_index'], result['clip_index']) == (1, 0)


def test_a_take_lane_clip_in_no_listed_lane_is_not_found():
    result = identity(build(Clip('Lost'), [Track('A', [Lane('L', [Clip('Lost')])])]))
    assert result['is_take_lane_clip'] is True
    assert result['found'] is False and result['matches'] == 0
    assert result['lane_index'] is None


def test_an_ambiguous_match_is_not_reported_as_found():
    clip = Clip('Twice')
    result = identity(build(clip, [Track('A', [Lane('L', [clip]), Lane('M', [clip])])]))
    assert result['matches'] == 2
    assert result['found'] is False and result['lane_index'] is None


def test_a_track_without_take_lanes_is_skipped():
    clip = Clip('Here')
    group = types.SimpleNamespace(name='Group', arrangement_clips=[])
    result = identity(build(clip, [group, Track('A', [Lane('L', [clip])])]))
    assert result['track_index'] == 1


def test_reading_changes_nothing_and_stays_off_the_main_thread():
    clip = Clip('Keep')
    lane = Lane('L', [clip])
    track = Track('A', [lane], [Clip('Main', take_lane=False)])
    script = build(clip, [track])
    before = (list(track.take_lanes), list(lane.arrangement_clips), clip.name,
              list(track.arrangement_clips))
    identity(script)
    assert (list(track.take_lanes), list(lane.arrangement_clips), clip.name,
            list(track.arrangement_clips)) == before
    script.schedule_message.assert_not_called()


def test_it_is_a_read_command():
    assert 'get_detail_clip_identity' not in MAIN_THREAD_COMMANDS


def test_a_failure_is_reported_as_an_error_reply():
    script = build(None, [])
    script._song.view = None
    reply = script._process_command({'type': 'get_detail_clip_identity', 'params': {}})
    assert reply['status'] == 'error'


@pytest.mark.parametrize('flag', [1, 'yes', None])
def test_only_a_true_flag_counts(flag):
    clip = Clip('Flag')
    clip.is_take_lane_clip = flag
    result = identity(build(clip, [Track('A', [Lane('L', [clip])])]))
    assert result['is_take_lane_clip'] is False


# ── set_take_lane_name: the one write, limited to a take lane's name ──


def rename(script, **params):
    return script._process_command({'type': 'set_take_lane_name', 'params': dict(
        track_index=0, lane_index=1, expect_lane_name='Lane', name='temp-1', **params)})


def lanes_script():
    clips = [Clip('Keep', 0., 4.), Clip('', 8., 12.)]
    tracks = [Track('A', [Lane('Lane', [clips[0]]), Lane('Lane', [clips[1]]), Lane('Lane')],
                    [Clip('Main', take_lane=False)])]
    return build(None, tracks), tracks[0]


def test_the_rename_changes_only_the_named_lane_and_reads_the_name_back():
    script, track = lanes_script()
    before = [[(c.name, c.start_time, c.end_time) for c in lane.arrangement_clips]
              for lane in track.take_lanes]
    reply = rename(script)
    assert reply['status'] == 'success', reply
    assert reply['result'] == {'track_index': 0, 'lane_index': 1, 'name': 'temp-1'}
    assert [lane.name for lane in track.take_lanes] == ['Lane', 'temp-1', 'Lane']
    assert [[(c.name, c.start_time, c.end_time) for c in lane.arrangement_clips]
            for lane in track.take_lanes] == before
    assert [c.name for c in track.arrangement_clips] == ['Main']


def test_the_rename_runs_on_the_main_thread_and_is_listed_as_modifying():
    from MCP_Server import connection
    script, _ = lanes_script()
    rename(script)
    script.schedule_message.assert_called_once()
    assert 'set_take_lane_name' in MAIN_THREAD_COMMANDS
    assert 'set_take_lane_name' in connection.MODIFYING_COMMANDS


@pytest.mark.parametrize('expect', ['Other', '', 'lane'])
def test_a_lane_that_is_not_named_as_expected_is_not_renamed(expect):
    script, track = lanes_script()
    reply = script._process_command({'type': 'set_take_lane_name', 'params': dict(
        track_index=0, lane_index=1, expect_lane_name=expect, name='temp-1')})
    assert reply['status'] == 'error' and 'is named' in reply['message']
    assert [lane.name for lane in track.take_lanes] == ['Lane', 'Lane', 'Lane']


@pytest.mark.parametrize('index', [-1, 3, 99, True, '1', None, 1.0])
def test_a_lane_index_out_of_range_or_not_an_integer_is_refused(index):
    script, track = lanes_script()
    reply = script._process_command({'type': 'set_take_lane_name', 'params': dict(
        track_index=0, lane_index=index, expect_lane_name='Lane', name='temp-1')})
    assert reply['status'] == 'error'
    assert [lane.name for lane in track.take_lanes] == ['Lane', 'Lane', 'Lane']


@pytest.mark.parametrize('params', [
    {'name': ''}, {'name': '   '}, {'name': None}, {'name': 5},
    {'expect_lane_name': None}, {'expect_lane_name': 5}])
def test_a_bad_name_is_refused_and_nothing_is_renamed(params):
    script, track = lanes_script()
    merged = dict(track_index=0, lane_index=1, expect_lane_name='Lane', name='temp-1')
    merged.update(params)
    reply = script._process_command({'type': 'set_take_lane_name', 'params': merged})
    assert reply['status'] == 'error'
    assert [lane.name for lane in track.take_lanes] == ['Lane', 'Lane', 'Lane']


def test_the_rename_of_a_track_without_take_lanes_is_an_error():
    script, track = lanes_script()
    del track.take_lanes
    assert rename(script)['status'] == 'error'


def test_the_identity_reply_says_the_script_can_rename_a_take_lane():
    assert identity(build(None, []))['features'] == ['take_lane_rename']
