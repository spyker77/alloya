from src.taskiq import TASK_RESULT_TTL_SECONDS, broker, result_backend


def test_the_broker_read_never_times_out_under_a_quiet_queue():
    assert broker.connection_pool.connection_kwargs["socket_timeout"] is None
    assert broker.connection_pool.connection_kwargs["socket_connect_timeout"] == 5


def test_task_results_expire_instead_of_accumulating_forever():
    assert result_backend.result_ex_time == TASK_RESULT_TTL_SECONDS
    assert TASK_RESULT_TTL_SECONDS > 0
