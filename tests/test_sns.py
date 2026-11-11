"""Tests for SNS (Simple Notification Service) support in CURGen.

This module contains comprehensive tests for SNS models, director operations,
pricing calculations, CUR row generation, and selectors.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.models import (
    ResourceState,
    SNSStateTransition,
    SNSTopicResource,
    SNSTopicState,
)
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import ScenarioConfig, ScriptedEvent


class TestSNSTopicState:
    """Tests for SNSTopicState enum."""

    def test_creating_state(self) -> None:
        """Test CREATING state value."""
        assert SNSTopicState.CREATING.value == "creating"

    def test_active_state(self) -> None:
        """Test ACTIVE state value."""
        assert SNSTopicState.ACTIVE.value == "active"

    def test_deleting_state(self) -> None:
        """Test DELETING state value."""
        assert SNSTopicState.DELETING.value == "deleting"

    def test_deleted_state(self) -> None:
        """Test DELETED state value."""
        assert SNSTopicState.DELETED.value == "deleted"

    def test_all_states_present(self) -> None:
        """Test all expected states are present."""
        expected_states = {"creating", "active", "deleting", "deleted"}
        actual_states = {state.value for state in SNSTopicState}
        assert actual_states == expected_states


class TestSNSStateTransition:
    """Tests for SNSStateTransition model."""

    def test_create_state_transition(self) -> None:
        """Test creating a state transition."""
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        transition = SNSStateTransition(
            state=SNSTopicState.CREATING,
            timestamp=timestamp,
        )
        assert transition.state == SNSTopicState.CREATING
        assert transition.timestamp == timestamp

    def test_transition_to_active(self) -> None:
        """Test transition to ACTIVE state."""
        timestamp = datetime(2024, 1, 15, 10, 5, 0)
        transition = SNSStateTransition(
            state=SNSTopicState.ACTIVE,
            timestamp=timestamp,
        )
        assert transition.state == SNSTopicState.ACTIVE

    def test_transition_to_deleting(self) -> None:
        """Test transition to DELETING state."""
        timestamp = datetime(2024, 1, 15, 10, 10, 0)
        transition = SNSStateTransition(
            state=SNSTopicState.DELETING,
            timestamp=timestamp,
        )
        assert transition.state == SNSTopicState.DELETING

    def test_transition_to_deleted(self) -> None:
        """Test transition to DELETED state."""
        timestamp = datetime(2024, 1, 15, 10, 15, 0)
        transition = SNSStateTransition(
            state=SNSTopicState.DELETED,
            timestamp=timestamp,
        )
        assert transition.state == SNSTopicState.DELETED


class TestSNSTopicResource:
    """Tests for SNSTopicResource model."""

    def test_create_standard_topic(self) -> None:
        """Test creating a standard SNS topic."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:my-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="my-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:my-topic",
        )
        assert topic.topic_name == "my-topic"
        assert topic.topic_arn == "arn:aws:sns:us-east-1:123456789012:my-topic"
        assert topic.fifo_topic is False
        assert topic.content_based_deduplication is False
        assert topic.sns_state == SNSTopicState.CREATING

    def test_create_fifo_topic(self) -> None:
        """Test creating a FIFO SNS topic."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:my-topic.fifo",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="my-topic.fifo",
            topic_arn="arn:aws:sns:us-east-1:123456789012:my-topic.fifo",
            fifo_topic=True,
            content_based_deduplication=True,
        )
        assert topic.fifo_topic is True
        assert topic.content_based_deduplication is True
        assert topic.topic_name.endswith(".fifo")

    def test_topic_with_display_name(self) -> None:
        """Test creating a topic with display name."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:alerts",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="alerts",
            topic_arn="arn:aws:sns:us-east-1:123456789012:alerts",
            display_name="Critical Alerts",
        )
        assert topic.display_name == "Critical Alerts"

    def test_topic_with_kms_encryption(self) -> None:
        """Test creating a topic with KMS encryption."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:encrypted-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="encrypted-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:encrypted-topic",
            kms_master_key_id="alias/aws/sns",
        )
        assert topic.kms_master_key_id == "alias/aws/sns"

    def test_topic_with_custom_notifications(self) -> None:
        """Test creating a topic with custom monthly notifications."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:high-volume",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="high-volume",
            topic_arn="arn:aws:sns:us-east-1:123456789012:high-volume",
            monthly_notifications=10000000,
        )
        assert topic.monthly_notifications == 10000000

    def test_topic_with_tags(self) -> None:
        """Test creating a topic with tags."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:tagged-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="tagged-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:tagged-topic",
            tags={"Environment": "production", "Team": "platform"},
        )
        assert topic.tags["Environment"] == "production"
        assert topic.tags["Team"] == "platform"

    def test_state_transitions_list(self) -> None:
        """Test adding state transitions to a topic."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:transitions",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="transitions",
            topic_arn="arn:aws:sns:us-east-1:123456789012:transitions",
        )

        # Add initial transition
        topic.state_transitions.append(
            SNSStateTransition(
                state=SNSTopicState.CREATING,
                timestamp=datetime(2024, 1, 15, 10, 0, 0),
            )
        )

        # Add active transition
        topic.state_transitions.append(
            SNSStateTransition(
                state=SNSTopicState.ACTIVE,
                timestamp=datetime(2024, 1, 15, 10, 0, 2),
            )
        )

        assert len(topic.state_transitions) == 2
        assert topic.state_transitions[0].state == SNSTopicState.CREATING
        assert topic.state_transitions[1].state == SNSTopicState.ACTIVE

    def test_default_monthly_notifications(self) -> None:
        """Test default monthly notifications value."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:default-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="default-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:default-topic",
        )
        assert topic.monthly_notifications == 100000


class TestSNSPricing:
    """Tests for SNS pricing calculations."""

    def test_standard_topic_pricing(self) -> None:
        """Test pricing for standard SNS topic."""
        loader = PricingLoader()
        price = loader.get_sns_hourly_price(
            monthly_notifications=1000000,
            region="us-east-1",
            fifo_topic=False,
        )
        # $0.50 per million * 1 million / 730 hours
        expected = (0.50 * 1) / 730
        assert price == pytest.approx(expected, rel=0.01)

    def test_fifo_topic_pricing(self) -> None:
        """Test pricing for FIFO SNS topic."""
        loader = PricingLoader()
        price = loader.get_sns_hourly_price(
            monthly_notifications=1000000,
            region="us-east-1",
            fifo_topic=True,
        )
        # FIFO is $0.30 per million
        expected = (0.30 * 1) / 730
        assert price == pytest.approx(expected, rel=0.01)

    def test_high_volume_pricing(self) -> None:
        """Test pricing scales with notification volume."""
        loader = PricingLoader()
        low_volume = loader.get_sns_hourly_price(
            monthly_notifications=1000000,
            region="us-east-1",
            fifo_topic=False,
        )
        high_volume = loader.get_sns_hourly_price(
            monthly_notifications=10000000,
            region="us-east-1",
            fifo_topic=False,
        )
        assert high_volume == pytest.approx(low_volume * 10, rel=0.01)

    def test_zero_notifications_pricing(self) -> None:
        """Test pricing for zero notifications."""
        loader = PricingLoader()
        price = loader.get_sns_hourly_price(
            monthly_notifications=0,
            region="us-east-1",
            fifo_topic=False,
        )
        assert price == 0.0

    def test_small_volume_pricing(self) -> None:
        """Test pricing for small notification volume."""
        loader = PricingLoader()
        price = loader.get_sns_hourly_price(
            monthly_notifications=100000,  # 100K notifications
            region="us-east-1",
            fifo_topic=False,
        )
        # $0.50 per million * 0.1 million / 730 hours
        expected = (0.50 * 0.1) / 730
        assert price == pytest.approx(expected, rel=0.01)


class TestSNSDecomposition:
    """Tests for SNS price decomposition into a real-unit LineItem."""

    @pytest.mark.parametrize("monthly_notifications", [1_000_000, 5_000_000])
    def test_price_sns_single_line_item_real_units(self, monthly_notifications: int) -> None:
        loader = PricingLoader()
        items = loader.price_sns(monthly_notifications=monthly_notifications)

        assert len(items) == 1
        item = items[0]
        assert isinstance(item, LineItem)
        assert item.usage_type == "Requests-Tier1"
        assert item.unit == "Requests"
        assert item.quantity == Decimal(monthly_notifications) / Decimal("730")
        assert item.rate == Decimal("0.5") / Decimal("1000000")
        assert item.cost == item.quantity * item.rate

    def test_price_sns_matches_summing_wrapper(self) -> None:
        loader = PricingLoader()
        for fifo in (False, True):
            for monthly_notifications in (1_000_000, 5_000_000):
                items = loader.price_sns(
                    monthly_notifications=monthly_notifications, fifo_topic=fifo
                )
                wrapper_price = loader.get_sns_hourly_price(
                    monthly_notifications=monthly_notifications, fifo_topic=fifo
                )
                assert abs(sum_line_items(items) - wrapper_price) < 1e-9


class TestSNSARN:
    """Tests for SNS ARN format."""

    def test_arn_format(self) -> None:
        """Test correct ARN format for SNS topics."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:my-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="my-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:my-topic",
        )

        # Verify ARN format
        arn_parts = topic.topic_arn.split(":")
        assert arn_parts[0] == "arn"
        assert arn_parts[1] == "aws"
        assert arn_parts[2] == "sns"
        assert arn_parts[3] == topic.region
        assert arn_parts[4] == topic.account_id
        assert arn_parts[5] == topic.topic_name

    def test_fifo_arn_format(self) -> None:
        """Test ARN format for FIFO topics."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:my-topic.fifo",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="my-topic.fifo",
            topic_arn="arn:aws:sns:us-east-1:123456789012:my-topic.fifo",
            fifo_topic=True,
        )

        # FIFO ARN should end with .fifo
        assert topic.topic_arn.endswith(".fifo")


class TestSNSResourceType:
    """Tests for SNS resource type field."""

    def test_resource_type_is_sns(self) -> None:
        """Test that resource_type is always 'sns'."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:test",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="test",
            topic_arn="arn:aws:sns:us-east-1:123456789012:test",
        )
        assert topic.resource_type == "sns"

    def test_default_resource_type(self) -> None:
        """Test that resource_type defaults to 'sns'."""
        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="test",
            topic_arn="arn:aws:sns:us-east-1:123456789012:test",
        )
        assert topic.resource_type == "sns"


class TestSNSSelector:
    """Tests for SNS selector functionality."""

    def test_selector_topic_name(self) -> None:
        """Test selecting by topic_name."""
        from curgen.selector import _matches_selector

        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:my-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="my-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:my-topic",
            sns_state=SNSTopicState.ACTIVE,
        )

        assert _matches_selector(topic, "topic_name", "my-topic") is True
        assert _matches_selector(topic, "topic_name", "other-topic") is False

    def test_selector_fifo_topic(self) -> None:
        """Test selecting by fifo_topic."""
        from curgen.selector import _matches_selector

        standard_topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:standard",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="standard",
            topic_arn="arn:aws:sns:us-east-1:123456789012:standard",
            fifo_topic=False,
        )

        fifo_topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:fifo.fifo",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="fifo.fifo",
            topic_arn="arn:aws:sns:us-east-1:123456789012:fifo.fifo",
            fifo_topic=True,
        )

        assert _matches_selector(standard_topic, "fifo_topic", "false") is True
        assert _matches_selector(standard_topic, "fifo_topic", "true") is False
        assert _matches_selector(fifo_topic, "fifo_topic", "true") is True
        assert _matches_selector(fifo_topic, "fifo_topic", "false") is False

    def test_selector_sns_state(self) -> None:
        """Test selecting by sns_state."""
        from curgen.selector import _matches_selector

        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:active-topic",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="active-topic",
            topic_arn="arn:aws:sns:us-east-1:123456789012:active-topic",
            sns_state=SNSTopicState.ACTIVE,
        )

        assert _matches_selector(topic, "sns_state", "active") is True
        assert _matches_selector(topic, "sns_state", "creating") is False
        assert _matches_selector(topic, "sns_state", "deleted") is False

    def test_selector_resource_type(self) -> None:
        """Test selecting by resource_type."""
        from curgen.selector import _matches_selector

        topic = SNSTopicResource(
            id="arn:aws:sns:us-east-1:123456789012:test",
            resource_type="sns",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            topic_name="test",
            topic_arn="arn:aws:sns:us-east-1:123456789012:test",
        )

        assert _matches_selector(topic, "resource_type", "sns") is True
        assert _matches_selector(topic, "resource_type", "sqs") is False


class TestSNSValidation:
    """Tests for SNS model validation."""

    def test_monthly_notifications_non_negative(self) -> None:
        """Test that monthly_notifications must be non-negative."""
        with pytest.raises(ValueError):
            SNSTopicResource(
                id="arn:aws:sns:us-east-1:123456789012:invalid",
                resource_type="sns",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.CREATING,
                created_at=datetime(2024, 1, 15, 10, 0, 0),
                topic_name="invalid",
                topic_arn="arn:aws:sns:us-east-1:123456789012:invalid",
                monthly_notifications=-1,
            )

    def test_topic_requires_name(self) -> None:
        """Test that topic_name is required."""
        with pytest.raises(ValueError):
            SNSTopicResource(
                id="arn:aws:sns:us-east-1:123456789012:test",
                resource_type="sns",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.CREATING,
                created_at=datetime(2024, 1, 15, 10, 0, 0),
                topic_arn="arn:aws:sns:us-east-1:123456789012:test",
            )

    def test_topic_requires_arn(self) -> None:
        """Test that topic_arn is required."""
        with pytest.raises(ValueError):
            SNSTopicResource(
                id="arn:aws:sns:us-east-1:123456789012:test",
                resource_type="sns",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.CREATING,
                created_at=datetime(2024, 1, 15, 10, 0, 0),
                topic_name="test",
            )


@pytest.fixture
def sample_scenario() -> ScenarioConfig:
    """Create a sample scenario configuration."""
    scenario_data = {
        "seed": 42,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 24,
            "accounts": [
                {
                    "id": "123456789012",
                    "name": "test-account",
                    "regions": ["us-east-1"],
                }
            ],
        },
        "scripted_events": [],
    }
    return ScenarioConfig.model_validate(scenario_data)


@pytest.fixture
def director(sample_scenario: ScenarioConfig, tmp_path: Path) -> FluxDirector:
    """Create a FluxDirector instance."""
    return FluxDirector(
        scenario=sample_scenario,
        output_dir=tmp_path,
    )


class TestSNSTopicUpdate:
    """Tests for updating an existing SNS topic's usage-volume attribute."""

    def test_update_sns_topic(self, director: FluxDirector) -> None:
        """Test updating monthly_notifications on an ACTIVE topic."""
        resource_id = director.create_sns_topic(
            topic_name="update-me",
            account_id="123456789012",
            region="us-east-1",
            monthly_notifications=100000,
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SNSTopicResource)
        resource.sns_state = SNSTopicState.ACTIVE
        resource.state = ResourceState.ACTIVE

        result = director.update_sns_topic(
            resource_id=resource_id,
            monthly_notifications=750000,
        )
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SNSTopicResource)
        assert resource.monthly_notifications == 750000
        # No transient state - SNS has no UPDATING state.
        assert resource.sns_state == SNSTopicState.ACTIVE
        assert resource.state == ResourceState.ACTIVE

    def test_update_sns_topic_not_active(self, director: FluxDirector) -> None:
        """Test updating a topic that is not ACTIVE returns False."""
        resource_id = director.create_sns_topic(
            topic_name="still-creating",
            account_id="123456789012",
            region="us-east-1",
        )

        # Resource is in CREATING state by default.
        result = director.update_sns_topic(
            resource_id=resource_id,
            monthly_notifications=500000,
        )
        assert result is False

    def test_update_sns_topic_not_found(self, director: FluxDirector) -> None:
        """Test updating a non-existent topic returns False."""
        result = director.update_sns_topic(
            resource_id="arn:aws:sns:us-east-1:123456789012:nonexistent",
            monthly_notifications=500000,
        )
        assert result is False


class TestSNSTopicUpdateScriptedEvent:
    """Tests for the update_sns_topics scripted-event action."""

    def test_update_sns_topics_via_scripted_event(self, director: FluxDirector) -> None:
        """Test create -> update via scripted events changes monthly_notifications."""
        create_event = ScriptedEvent(
            hour=0,
            action="create_sns_topics",
            count=1,
            topic_name="scripted-topic",
            account_id="123456789012",
        )
        director._execute_scripted_event(create_event)

        resources = [
            r for r in director.world.get_all_resources() if isinstance(r, SNSTopicResource)
        ]
        assert len(resources) == 1
        resource = resources[0]
        resource.sns_state = SNSTopicState.ACTIVE
        resource.state = ResourceState.ACTIVE

        update_event = ScriptedEvent(
            hour=1,
            action="update_sns_topics",
            selector="resource_type=sns",
            monthly_notifications=2000000,
        )
        director._execute_scripted_event(update_event)

        updated = director.world.get_resource(resource.id)
        assert updated is not None
        assert isinstance(updated, SNSTopicResource)
        assert updated.monthly_notifications == 2000000
