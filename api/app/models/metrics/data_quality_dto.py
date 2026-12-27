from typing import Dict, List, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationInfo,
    computed_field,
    field_validator,
)
from pydantic.alias_generators import to_camel

from app.models.exceptions import MetricsInternalError
from app.models.job_status import JobStatus
from app.models.model_dto import ModelType


class MedianMetrics(BaseModel):
    perc_25: Optional[float] = None
    median: Optional[float] = None
    perc_75: Optional[float] = None

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class MissingValue(BaseModel):
    count: int
    percentage: Optional[float] = None

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class ClassMedianMetrics(BaseModel):
    name: str
    mean: Optional[float] = None
    median_metrics: MedianMetrics

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class Histogram(BaseModel):
    buckets: List[float]
    reference_values: List[int]
    current_values: Optional[List[int]] = None

    @computed_field
    def reference_values_percentage(self) -> List[float]:
        s = sum(self.reference_values)
        return [round((i / s), 2) for i in self.reference_values]

    @computed_field
    def current_values_percentage(self) -> Optional[List[float]]:
        if self.current_values is None:
            return None
        s = sum(self.current_values)
        return [round((i / s), 2) for i in self.current_values]

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class FeatureMetrics(BaseModel):
    feature_name: str
    type: str
    missing_value: MissingValue

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class NumericalFeatureMetrics(FeatureMetrics):
    type: str = 'numerical'
    mean: Optional[float] = None
    std: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None
    median_metrics: MedianMetrics
    class_median_metrics: List[ClassMedianMetrics]
    histogram: Histogram

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class NumericalTargetMetrics(FeatureMetrics):
    type: str = 'numerical'
    mean: float
    std: float
    min: float
    max: float
    median_metrics: MedianMetrics
    histogram: Histogram

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class CategoryFrequency(BaseModel):
    name: str
    count: int
    frequency: Optional[float] = None

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class CategoricalFeatureMetrics(FeatureMetrics):
    type: str = 'categorical'
    category_frequency: List[CategoryFrequency]
    distinct_value: int

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class ClassMetrics(BaseModel):
    name: str
    count: int
    percentage: Optional[float] = None

    model_config = ConfigDict(
        populate_by_name=True, alias_generator=to_camel, protected_namespaces=()
    )


class ClassificationDataQuality(BaseModel):
    n_observations: int
    class_metrics: List[ClassMetrics]
    class_metrics_prediction: List[ClassMetrics]
    feature_metrics: List[NumericalFeatureMetrics | CategoricalFeatureMetrics]

    @field_validator('class_metrics', 'class_metrics_prediction')
    @classmethod
    def normalize_percentages(
        cls, metrics: List[ClassMetrics], info: ValidationInfo
    ) -> List[ClassMetrics]:
        # Older Spark jobs stored percentages on a 0-100 scale. Use the counts
        # since a stored value of 1 could mean either 1% or 100%.
        total = info.data.get('n_observations')
        if not total:
            return metrics
        return [
            metric.model_copy(update={'percentage': metric.count / total})
            if metric.percentage is not None
            else metric
            for metric in metrics
        ]

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        populate_by_name=True,
        alias_generator=to_camel,
        protected_namespaces=(),
    )


class RegressionDataQuality(BaseModel):
    n_observations: int
    target_metrics: NumericalTargetMetrics
    feature_metrics: List[NumericalFeatureMetrics | CategoricalFeatureMetrics]

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        populate_by_name=True,
        alias_generator=to_camel,
        protected_namespaces=(),
    )


class DataQualityDTO(BaseModel):
    job_status: JobStatus
    data_quality: Optional[ClassificationDataQuality | RegressionDataQuality]

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        populate_by_name=True,
        alias_generator=to_camel,
        protected_namespaces=(),
    )

    @staticmethod
    def from_dict(
        model_type: ModelType,
        job_status: JobStatus,
        data_quality_data: Optional[Dict],
    ) -> 'DataQualityDTO':
        """Create a DataQualityDTO from a dictionary of data."""
        if not data_quality_data:
            return DataQualityDTO(
                job_status=job_status,
                data_quality=None,
            )

        data_quality = DataQualityDTO._create_data_quality(
            model_type=model_type,
            data_quality_data=data_quality_data,
        )

        return DataQualityDTO(
            job_status=job_status,
            data_quality=data_quality,
        )

    @staticmethod
    def _create_data_quality(
        model_type: ModelType,
        data_quality_data: Dict,
    ) -> ClassificationDataQuality | RegressionDataQuality:
        """Create a specific data quality instance based on the model type."""
        if model_type in {ModelType.BINARY, ModelType.MULTI_CLASS}:
            return ClassificationDataQuality(**data_quality_data)
        if model_type == ModelType.REGRESSION:
            return RegressionDataQuality(**data_quality_data)
        raise MetricsInternalError(f'Invalid model type {model_type}')
