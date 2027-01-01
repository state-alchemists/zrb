from zrb.env.env import Env
from zrb.input.str_input import StrInput
from zrb.task.base.context import ensure_env_list, ensure_input_list


def test_no_env_is_an_empty_list():
    assert ensure_env_list(None) == []


def test_a_single_env_becomes_a_one_item_list():
    env = Env(name="HOST")
    assert ensure_env_list(env) == [env]


def test_a_sequence_of_envs_keeps_its_order_and_drops_none():
    first, second = Env(name="HOST"), Env(name="PORT")
    assert ensure_env_list([first, None, second]) == [first, second]
    assert ensure_env_list((None,)) == []


def test_inputs_follow_the_same_rules():
    name, age = StrInput(name="name"), StrInput(name="age")
    assert ensure_input_list(None) == []
    assert ensure_input_list(name) == [name]
    assert ensure_input_list([name, None, age]) == [name, age]
