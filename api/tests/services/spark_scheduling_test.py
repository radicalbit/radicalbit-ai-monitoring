from contextlib import contextmanager
import json
from unittest.mock import MagicMock, patch

from kubernetes import client as k8s
from pydantic import ValidationError
import pytest
from spark_on_k8s.client import SparkOnK8S

from app.core.config.config import AppConfig, SparkConfig
from app.services.file_service import FileService
from app.services.spark_k8s_service import SparkK8SService
from app.services.spark_scheduling import (
    EXECUTOR_POD_TEMPLATE_DIR,
    EXECUTOR_POD_TEMPLATE_FILE,
    EXECUTOR_POD_TEMPLATE_PATH,
    spark_scheduling_arguments,
)

NODE_SELECTOR = {'dedicated': 'spark'}
TOLERATIONS = [
    {'key': 'dedicated', 'operator': 'Equal', 'value': 'spark', 'effect': 'NoSchedule'},
    {'operator': 'Exists', 'effect': 'NoExecute', 'tolerationSeconds': 60},
]
SCHEDULING_ENV = (
    'SPARK_DRIVER_NODE_SELECTOR',
    'SPARK_DRIVER_TOLERATIONS',
    'SPARK_EXECUTOR_NODE_SELECTOR',
    'SPARK_EXECUTOR_TOLERATIONS',
)
# What FileService passes to submit_app without any scheduling configured
SUBMIT_APP_ARGUMENTS = {
    'image',
    'app_path',
    'app_arguments',
    'app_name',
    'namespace',
    'service_account',
    'image_pull_policy',
    'app_waiter',
    'secret_values',
    'driver_annotations',
    'executor_annotations',
    'driver_resources',
    'executor_resources',
    'executor_instances',
}


@pytest.fixture(autouse=True)
def no_scheduling_env(monkeypatch):
    for name in SCHEDULING_ENV:
        monkeypatch.delenv(name, raising=False)


def configured() -> SparkConfig:
    return SparkConfig(
        spark_driver_node_selector=NODE_SELECTOR,
        spark_driver_tolerations=TOLERATIONS[:1],
        spark_executor_node_selector={'pool': 'executors'},
        spark_executor_tolerations=TOLERATIONS,
    )


def submit_with(spark_config: SparkConfig) -> dict:
    """Run FileService's submission with the given Spark config; return the kwargs."""
    spark_k8s_client = MagicMock()
    service = FileService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        spark_k8s_client,
    )
    with patch(
        'app.services.file_service.get_config',
        return_value=AppConfig(spark_config=spark_config),
    ):
        service._FileService__submit_app('reference-job', 'local:///job.py', ['a'])
    spark_k8s_client.submit_app.assert_called_once()
    return spark_k8s_client.submit_app.call_args.kwargs


def test_settings_are_empty_by_default():
    spark_config = SparkConfig()
    assert spark_config.spark_driver_node_selector == {}
    assert spark_config.spark_driver_tolerations == []
    assert spark_config.spark_executor_node_selector == {}
    assert spark_config.spark_executor_tolerations == []
    assert spark_scheduling_arguments(spark_config) == {}


def test_settings_are_read_from_json_env(monkeypatch):
    monkeypatch.setenv('SPARK_DRIVER_NODE_SELECTOR', json.dumps(NODE_SELECTOR))
    monkeypatch.setenv('SPARK_DRIVER_TOLERATIONS', json.dumps(TOLERATIONS[:1]))
    monkeypatch.setenv('SPARK_EXECUTOR_NODE_SELECTOR', '{"pool": "executors"}')
    monkeypatch.setenv('SPARK_EXECUTOR_TOLERATIONS', json.dumps(TOLERATIONS))
    spark_config = SparkConfig()
    assert spark_config.spark_driver_node_selector == NODE_SELECTOR
    assert spark_config.spark_executor_node_selector == {'pool': 'executors'}
    assert spark_config.spark_driver_tolerations[0].key == 'dedicated'
    assert spark_config.spark_executor_tolerations[1].toleration_seconds == 60
    assert [
        toleration.model_dump(by_alias=True, exclude_none=True)
        for toleration in spark_config.spark_executor_tolerations
    ] == TOLERATIONS


@pytest.mark.parametrize(
    'toleration',
    [
        {'operator': 'Sometimes'},
        {'effect': 'NoRun'},
        {'key': 'dedicated', 'unknownField': 'x'},
    ],
)
def test_invalid_tolerations_are_rejected(monkeypatch, toleration):
    monkeypatch.setenv('SPARK_EXECUTOR_TOLERATIONS', json.dumps([toleration]))
    with pytest.raises(ValidationError):
        SparkConfig()


def test_submit_app_gets_no_scheduling_when_unset():
    assert set(submit_with(SparkConfig())) == SUBMIT_APP_ARGUMENTS


def test_submit_app_gets_the_configured_scheduling():
    kwargs = submit_with(configured())
    assert set(kwargs) - SUBMIT_APP_ARGUMENTS == {
        'driver_node_selector',
        'driver_tolerations',
        'executor_node_selector',
        'driver_ephemeral_configmaps_volumes',
        'executor_pod_template_path',
    }
    assert kwargs['driver_node_selector'] == NODE_SELECTOR
    assert kwargs['driver_tolerations'] == [
        k8s.V1Toleration(
            key='dedicated', operator='Equal', value='spark', effect='NoSchedule'
        )
    ]
    assert kwargs['executor_node_selector'] == {'pool': 'executors'}
    assert kwargs['executor_pod_template_path'] == EXECUTOR_POD_TEMPLATE_PATH
    [configmap] = kwargs['driver_ephemeral_configmaps_volumes']
    assert configmap['mount_path'] == EXECUTOR_POD_TEMPLATE_DIR
    [source] = configmap['sources']
    assert source['name'] == EXECUTOR_POD_TEMPLATE_FILE
    assert json.loads(source['text']) == {
        'apiVersion': 'v1',
        'kind': 'Pod',
        'spec': {'tolerations': TOLERATIONS},
    }


def test_only_the_configured_scheduling_is_passed():
    spark_config = SparkConfig(spark_executor_node_selector=NODE_SELECTOR)
    assert spark_scheduling_arguments(spark_config) == {
        'executor_node_selector': NODE_SELECTOR
    }


def test_spark_k8s_service_passes_the_configured_scheduling():
    spark_k8s_client = MagicMock()
    with patch(
        'app.services.spark_k8s_service.get_config',
        return_value=AppConfig(
            spark_config=SparkConfig(spark_driver_node_selector=NODE_SELECTOR)
        ),
    ):
        SparkK8SService(spark_k8s_client).run_job('job')
    kwargs = spark_k8s_client.submit_app.call_args.kwargs
    assert kwargs['driver_node_selector'] == NODE_SELECTOR
    assert 'executor_pod_template_path' not in kwargs


def test_scheduling_reaches_the_driver_pod_and_the_executor_conf():
    api = MagicMock()
    api.create_namespaced_pod.side_effect = lambda namespace, body: k8s.V1Pod(
        metadata=k8s.V1ObjectMeta(name=body.metadata.name, uid='uid')
    )

    @contextmanager
    def fake_client():
        yield MagicMock()

    manager = MagicMock()
    manager.client = fake_client
    with patch('spark_on_k8s.client.k8s.CoreV1Api', return_value=api):
        SparkOnK8S(k8s_client_manager=manager).submit_app(
            image='spark:test',
            app_path='local:///job.py',
            app_name='job',
            app_waiter='no_wait',
            **spark_scheduling_arguments(configured()),
        )
    pod = api.create_namespaced_pod.call_args.kwargs['body']
    assert pod.spec.node_selector == NODE_SELECTOR
    assert [toleration.key for toleration in pod.spec.tolerations] == ['dedicated']
    args = pod.spec.containers[0].args
    assert 'spark.kubernetes.executor.node.selector.pool=executors' in args
    assert (
        f'spark.kubernetes.executor.podTemplateFile={EXECUTOR_POD_TEMPLATE_PATH}'
        in args
    )
    [mount] = pod.spec.containers[0].volume_mounts
    assert mount.mount_path == EXECUTOR_POD_TEMPLATE_DIR
    [volume] = pod.spec.volumes
    configmap = api.create_namespaced_config_map.call_args.kwargs['body']
    assert configmap.metadata.name == volume.config_map.name == mount.name
    assert json.loads(configmap.data[EXECUTOR_POD_TEMPLATE_FILE])['spec'] == {
        'tolerations': TOLERATIONS
    }
