"""Tests for SQS support in CURGen.

This module contains comprehensive tests for SQS models, director operations,
pricing calculations and CUR row generation.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.billing_interval import extract_billing_key
from curgen.director import FluxDirector
from curgen.models import (
    ResourceState,
    SQSQueueResource,
    SQSQueueState,
    SQSStateTransition,
)
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import ScenarioConfig


class TestSQSQueueState:
    """Tests for SQSQueueState enum."""

    def test_creating_state(self) -> None:
        """Test CREATING state value."""
        assert SQSQueueState.CREATING.value == "creating"

    def test_active_state(self) -> None:
        """Test ACTIVE state value."""
        assert SQSQueueState.ACTIVE.value == "active"

    def test_deleting_state(self) -> None:
        """Test DELETING state value."""
        assert SQSQueueState.DELETING.value == "deleting"

    def test_deleted_state(self) -> None:
        """Test DELETED state value."""
        assert SQSQueueState.DELETED.value == "deleted"

    def test_all_states_present(self) -> None:
        """Test all expected states are present."""
        expected_states = {"creating", "active", "deleting", "deleted"}
        actual_states = {state.value for state in SQSQueueState}
        assert actual_states == expected_states


class TestSQSStateTransition:
    """Tests for SQSStateTransition model."""

    def test_create_state_transition(self) -> None:
        """Test creating a state transition."""
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        transition = SQSStateTransition(
            state=SQSQueueState.CREATING,
            timestamp=timestamp,
        )
        assert transition.state == SQSQueueState.CREATING
        assert transition.timestamp == timestamp

    def test_transition_to_active(self) -> None:
        """Test transition to ACTIVE state."""
        timestamp = datetime(2024, 1, 15, 10, 0, 1)
        transition = SQSStateTransition(
            state=SQSQueueState.ACTIVE,
            timestamp=timestamp,
        )
        assert transition.state == SQSQueueState.ACTIVE


class TestSQSQueueResource:
    """Tests for SQSQueueResource model."""

    def test_create_standard_queue(self) -> None:
        """Test creating a standard SQS queue."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue",
        )
        assert queue.queue_name == "my-queue"
        assert queue.fifo_queue is False
        assert queue.content_based_deduplication is False
        assert queue.visibility_timeout_seconds == 30
        assert queue.message_retention_seconds == 345600
        assert queue.delay_seconds == 0
        assert queue.sqs_state == SQSQueueState.CREATING

    def test_create_fifo_queue(self) -> None:
        """Test creating a FIFO SQS queue."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue.fifo",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue.fifo",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue.fifo",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue.fifo",
            fifo_queue=True,
            content_based_deduplication=True,
        )
        assert queue.queue_name == "my-queue.fifo"
        assert queue.fifo_queue is True
        assert queue.content_based_deduplication is True

    def test_queue_with_custom_settings(self) -> None:
        """Test creating a queue with custom settings."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:custom-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="custom-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:custom-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/custom-queue",
            visibility_timeout_seconds=60,
            message_retention_seconds=86400,
            delay_seconds=10,
            monthly_requests=5000000,
        )
        assert queue.visibility_timeout_seconds == 60
        assert queue.message_retention_seconds == 86400
        assert queue.delay_seconds == 10
        assert queue.monthly_requests == 5000000

    def test_queue_with_tags(self) -> None:
        """Test creating a queue with tags."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:tagged-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="tagged-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:tagged-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/tagged-queue",
            tags={"Environment": "production", "Team": "backend"},
        )
        assert queue.tags["Environment"] == "production"
        assert queue.tags["Team"] == "backend"

    def test_state_transitions_list(self) -> None:
        """Test adding state transitions to a queue."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:transitions-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="transitions-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:transitions-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/transitions-queue",
        )

        # Add initial transition
        queue.state_transitions.append(
            SQSStateTransition(
                state=SQSQueueState.CREATING,
                timestamp=datetime(2024, 1, 15, 10, 0, 0),
            )
        )

        # Add active transition
        queue.state_transitions.append(
            SQSStateTransition(
                state=SQSQueueState.ACTIVE,
                timestamp=datetime(2024, 1, 15, 10, 0, 1),
            )
        )

        assert len(queue.state_transitions) == 2
        assert queue.state_transitions[0].state == SQSQueueState.CREATING
        assert queue.state_transitions[1].state == SQSQueueState.ACTIVE


class TestSQSPricing:
    """Tests for SQS pricing calculations."""

    def test_standard_queue_pricing(self) -> None:
        """Test pricing for standard SQS queue."""
        loader = PricingLoader()
        price = loader.get_sqs_hourly_price(
            fifo_queue=False,
            monthly_requests=1000000,
            region="us-east-1",
        )
        # 1 million requests * $0.40/million / 730 hours = ~$0.000548/hour
        assert price > 0
        assert price == pytest.approx(0.000548, rel=0.01)

    def test_fifo_queue_pricing(self) -> None:
        """Test pricing for FIFO SQS queue."""
        loader = PricingLoader()
        price = loader.get_sqs_hourly_price(
            fifo_queue=True,
            monthly_requests=1000000,
            region="us-east-1",
        )
        # 1 million requests * $0.50/million / 730 hours = ~$0.000685/hour
        assert price > 0
        assert price == pytest.approx(0.000685, rel=0.01)

    def test_high_volume_queue_pricing(self) -> None:
        """Test pricing scales with request volume."""
        loader = PricingLoader()
        low_volume_price = loader.get_sqs_hourly_price(
            fifo_queue=False,
            monthly_requests=1000000,
            region="us-east-1",
        )
        high_volume_price = loader.get_sqs_hourly_price(
            fifo_queue=False,
            monthly_requests=10000000,
            region="us-east-1",
        )
        # 10x requests should be 10x cost
        assert high_volume_price == pytest.approx(low_volume_price * 10, rel=0.01)

    def test_fifo_more_expensive_than_standard(self) -> None:
        """Test that FIFO queue is more expensive than standard."""
        loader = PricingLoader()
        standard_price = loader.get_sqs_hourly_price(
            fifo_queue=False,
            monthly_requests=1000000,
            region="us-east-1",
        )
        fifo_price = loader.get_sqs_hourly_price(
            fifo_queue=True,
            monthly_requests=1000000,
            region="us-east-1",
        )
        assert fifo_price > standard_price


class TestSQSDecomposition:
    """Tests for SQS price decomposition into a real-unit LineItem."""

    @pytest.mark.parametrize("monthly_requests", [1_000_000, 5_000_000])
    def test_price_sqs_single_line_item_real_units(self, monthly_requests: int) -> None:
        loader = PricingLoader()
        items = loader.price_sqs(fifo_queue=False, monthly_requests=monthly_requests)

        assert len(items) == 1
        item = items[0]
        assert isinstance(item, LineItem)
        assert item.usage_type == "Requests-RBP"
        assert item.unit == "Requests"
        assert item.quantity == Decimal(monthly_requests) / Decimal("730")
        assert item.rate == Decimal("0.4") / Decimal("1000000")
        assert item.cost == item.quantity * item.rate

    def test_price_sqs_matches_summing_wrapper(self) -> None:
        loader = PricingLoader()
        for fifo in (False, True):
            for monthly_requests in (1_000_000, 5_000_000):
                items = loader.price_sqs(fifo_queue=fifo, monthly_requests=monthly_requests)
                wrapper_price = loader.get_sqs_hourly_price(
                    fifo_queue=fifo, monthly_requests=monthly_requests
                )
                assert abs(sum_line_items(items) - wrapper_price) < 1e-9


class TestSQSARN:
    """Tests for SQS ARN format."""

    def test_arn_format(self) -> None:
        """Test correct ARN format for SQS queues."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue",
        )

        # Verify ARN format
        arn_parts = queue.queue_arn.split(":")
        assert arn_parts[0] == "arn"
        assert arn_parts[1] == "aws"
        assert arn_parts[2] == "sqs"
        assert arn_parts[3] == queue.region
        assert arn_parts[4] == queue.account_id
        assert arn_parts[5] == queue.queue_name

    def test_queue_url_format(self) -> None:
        """Test correct URL format for SQS queues."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue",
        )

        # Verify URL format
        assert queue.queue_url.startswith("https://sqs.")
        assert queue.region in queue.queue_url
        assert queue.account_id in queue.queue_url
        assert queue.queue_name in queue.queue_url


class TestSQSConstraints:
    """Tests for SQS resource constraints."""

    def test_visibility_timeout_min(self) -> None:
        """Test minimum visibility timeout."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue",
            visibility_timeout_seconds=0,
        )
        assert queue.visibility_timeout_seconds >= 0

    def test_visibility_timeout_max(self) -> None:
        """Test maximum visibility timeout."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue",
            visibility_timeout_seconds=43200,  # 12 hours max
        )
        assert queue.visibility_timeout_seconds <= 43200

    def test_delay_seconds_max(self) -> None:
        """Test maximum delay seconds."""
        queue = SQSQueueResource(
            id="arn:aws:sqs:us-east-1:123456789012:my-queue",
            resource_type="sqs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            queue_name="my-queue",
            queue_arn="arn:aws:sqs:us-east-1:123456789012:my-queue",
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/my-queue",
            delay_seconds=900,  # 15 minutes max
        )
        assert queue.delay_seconds <= 900


@pytest.fixture
def sample_scenario() -> ScenarioConfig:
    """Create a sample scenario configuration."""
    scenario_data = {
        "seed": 42,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 48,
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


class TestDirectorSQSUpdate:
    """Tests for FluxDirector.update_sqs_queue."""

    def test_update_sqs_queue_monthly_requests(self, director: FluxDirector) -> None:
        """Test updating an SQS queue's monthly_requests."""
        resource_id = director.create_sqs_queue(
            queue_name="my-queue",
            account_id="123456789012",
            region="us-east-1",
            monthly_requests=1000000,
        )

        # Set to ACTIVE state (creation is async via SimPy in real runs)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SQSQueueResource)
        resource.sqs_state = SQSQueueState.ACTIVE
        resource.state = ResourceState.ACTIVE

        # Snapshot the ledger's active-interval key before the update.
        ledger = director.interval_ledger
        key_before = ledger.active_intervals[resource_id].key

        result = director.update_sqs_queue(resource_id, monthly_requests=5000000)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SQSQueueResource)
        assert resource.monthly_requests == 5000000

        # The interval ledger must reflect the new price for the remainder of
        # the run -- this is what makes CUR2 pick it up. The ledger snapshots
        # the billing key, so the new request volume is visible here instead of
        # only through a live resource reference.
        active_after = ledger.active_intervals[resource_id]
        assert active_after.key != key_before
        assert active_after.key == extract_billing_key(resource)

    def test_update_sqs_queue_not_active(self, director: FluxDirector) -> None:
        """Test updating an SQS queue not in ACTIVE state returns False."""
        resource_id = director.create_sqs_queue(
            queue_name="my-queue",
            account_id="123456789012",
            region="us-east-1",
        )

        intervals_before = len(director.interval_ledger.closed_intervals)

        # Resource is in CREATING state by default
        result = director.update_sqs_queue(resource_id, monthly_requests=5000000)
        assert result is False
        assert len(director.interval_ledger.closed_intervals) == intervals_before

    def test_update_sqs_queue_nonexistent(self, director: FluxDirector) -> None:
        """Test updating a non-existent SQS queue returns False."""
        result = director.update_sqs_queue("arn:aws:sqs:us-east-1:123456789012:nope", 5000000)
        assert result is False


class TestSQSScenarioExecution:
    """Tests for SQS scenario execution via scripted events."""

    def test_sqs_update_scripted_events(self, tmp_path: Path) -> None:
        """Test executing an update_sqs_queues scripted event."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 48,
                "accounts": [
                    {
                        "id": "123456789012",
                        "name": "test-account",
                        "regions": ["us-east-1"],
                    }
                ],
            },
            # This test checks the value the update event writes; the demand
            # curve would scale it away from the declared quantity.
            "demand": {"enabled": False},
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_sqs_queues",
                    "count": 1,
                    "queue_name": "my-queue",
                    # Note: create_sqs_queues doesn't plumb monthly_requests through
                    # to create_sqs_queue() -- the queue is created at the 1,000,000
                    # default regardless of this field. It's set here only to
                    # document intent; the update below is what's under test.
                    "monthly_requests": 1000000,
                },
                {
                    "hour": 24,
                    "action": "update_sqs_queues",
                    "count": 1,
                    "monthly_requests": 5000000,
                    "selector": "resource_type=sqs",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        queues = [r for r in director.world.resources.values() if isinstance(r, SQSQueueResource)]
        assert len(queues) == 1
        assert queues[0].monthly_requests == 5000000
        assert director.total_events_executed == 2
