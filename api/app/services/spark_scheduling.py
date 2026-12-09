"""Scheduling of the Spark driver and executor pods, as spark-on-k8s arguments.

The driver gets its node selector and tolerations through `submit_app`'s
`driver_node_selector` and `driver_tolerations`, the executors their node selector
through `executor_node_selector`. Neither spark-on-k8s nor a Spark conf sets executor
tolerations, so they go in an executor pod template (`executor_pod_template_path`),
which the driver reads from a ConfigMap that spark-on-k8s creates per application
(`driver_ephemeral_configmaps_volumes`), owned by the driver pod. When set, it
replaces any template from `SPARK_ON_K8S_EXECUTOR_POD_TEMPLATE_PATH`.
"""

import json
from typing import Any, Dict, List

from kubernetes import client as k8s

from app.core.config.config import SparkConfig, SparkToleration

EXECUTOR_POD_TEMPLATE_DIR = '/opt/spark/executor-pod-template'
EXECUTOR_POD_TEMPLATE_FILE = 'pod-template.json'
EXECUTOR_POD_TEMPLATE_PATH = f'{EXECUTOR_POD_TEMPLATE_DIR}/{EXECUTOR_POD_TEMPLATE_FILE}'


def _k8s_toleration(toleration: SparkToleration) -> k8s.V1Toleration:
    return k8s.V1Toleration(
        key=toleration.key,
        operator=toleration.operator,
        value=toleration.value,
        effect=toleration.effect,
        toleration_seconds=toleration.toleration_seconds,
    )


def _executor_pod_template(tolerations: List[SparkToleration]) -> str:
    return json.dumps(
        {
            'apiVersion': 'v1',
            'kind': 'Pod',
            'spec': {
                'tolerations': [
                    toleration.model_dump(by_alias=True, exclude_none=True)
                    for toleration in tolerations
                ]
            },
        }
    )


def spark_scheduling_arguments(spark_config: SparkConfig) -> Dict[str, Any]:
    """Return the `submit_app` arguments for the configured scheduling.

    Only the configured ones: with nothing configured, an empty dict, so the
    submitted pods are the same as without it.
    """
    arguments: Dict[str, Any] = {}
    if spark_config.spark_driver_node_selector:
        arguments['driver_node_selector'] = dict(
            spark_config.spark_driver_node_selector
        )
    if spark_config.spark_driver_tolerations:
        arguments['driver_tolerations'] = [
            _k8s_toleration(toleration)
            for toleration in spark_config.spark_driver_tolerations
        ]
    if spark_config.spark_executor_node_selector:
        arguments['executor_node_selector'] = dict(
            spark_config.spark_executor_node_selector
        )
    if spark_config.spark_executor_tolerations:
        arguments['driver_ephemeral_configmaps_volumes'] = [
            {
                'mount_path': EXECUTOR_POD_TEMPLATE_DIR,
                'sources': [
                    {
                        'name': EXECUTOR_POD_TEMPLATE_FILE,
                        'text': _executor_pod_template(
                            spark_config.spark_executor_tolerations
                        ),
                    }
                ],
            }
        ]
        arguments['executor_pod_template_path'] = EXECUTOR_POD_TEMPLATE_PATH
    return arguments
