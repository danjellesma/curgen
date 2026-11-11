"""Tests for KMS support in CURGen.

This module tests the KMS key lifecycle, pricing calculations,
and observer output formats.
"""

import json
from datetime import datetime
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import KMSKeyResource, KMSKeyState, KMSStateTransition, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.selector import select_resources
from curgen.world import WorldState


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a pricing loader with default data."""
    return PricingLoader()


@pytest.fixture
def world_state() -> WorldState:
    """Create a fresh world state for testing."""
    return WorldState(seed=42)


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


class TestKMSKeyModel:
    """Tests for the KMSKeyResource model."""

    def test_kms_resource_creation(self) -> None:
        """Test creating a KMSKeyResource with required fields."""
        resource = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
        )

        assert resource.resource_type == "kms"
        assert resource.key_id == "12345678-1234-1234-1234-123456789012"
        assert resource.key_spec == "SYMMETRIC_DEFAULT"
        assert resource.key_usage == "ENCRYPT_DECRYPT"
        assert resource.monthly_requests == 10000
        assert resource.kms_state == KMSKeyState.CREATING
        assert resource.alias is None
        assert resource.deletion_date is None
        assert resource.description == ""

    def test_kms_resource_with_alias(self) -> None:
        """Test creating a KMSKeyResource with an alias."""
        resource = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            alias="alias/my-key",
            description="My encryption key",
        )

        assert resource.alias == "alias/my-key"
        assert resource.description == "My encryption key"

    def test_kms_resource_asymmetric_key(self) -> None:
        """Test creating an asymmetric KMS key."""
        resource = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            key_spec="RSA_4096",
            key_usage="SIGN_VERIFY",
        )

        assert resource.key_spec == "RSA_4096"
        assert resource.key_usage == "SIGN_VERIFY"

    def test_kms_state_enum(self) -> None:
        """Test KMSKeyState enum values."""
        assert KMSKeyState.CREATING.value == "Creating"
        assert KMSKeyState.ENABLED.value == "Enabled"
        assert KMSKeyState.DISABLED.value == "Disabled"
        assert KMSKeyState.PENDING_DELETION.value == "PendingDeletion"
        assert KMSKeyState.DELETED.value == "Deleted"

    def test_kms_state_transition_model(self) -> None:
        """Test KMSStateTransition model."""
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        transition = KMSStateTransition(
            state=KMSKeyState.ENABLED,
            timestamp=timestamp,
        )

        assert transition.state == KMSKeyState.ENABLED
        assert transition.timestamp == timestamp


class TestKMSPricing:
    """Tests for KMS pricing calculations."""

    def test_symmetric_key_pricing(self, pricing_loader: PricingLoader) -> None:
        """Test hourly pricing for symmetric KMS keys."""
        price = pricing_loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT",
            monthly_requests=10000,
        )
        assert price > 0.0
        # Approximately $1/month for key + $0.03 for 10k requests = $1.03/730 hours
        assert price == pytest.approx(1.03 / 730, rel=0.1)

    def test_asymmetric_key_pricing(self, pricing_loader: PricingLoader) -> None:
        """Test hourly pricing for asymmetric KMS keys."""
        price = pricing_loader.get_kms_hourly_price(
            key_spec="RSA_4096",
            monthly_requests=10000,
        )
        assert price > 0.0
        # Approximately $1/month for key + $0.15 for 10k asymmetric requests = $1.15/730 hours
        assert price == pytest.approx(1.15 / 730, rel=0.1)

    def test_pricing_scales_with_requests(self, pricing_loader: PricingLoader) -> None:
        """Test that KMS pricing scales with request count."""
        price_low = pricing_loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT",
            monthly_requests=10000,
        )
        price_high = pricing_loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT",
            monthly_requests=100000,
        )
        assert price_high > price_low

    def test_asymmetric_more_expensive_than_symmetric(self, pricing_loader: PricingLoader) -> None:
        """Test that asymmetric keys have higher request costs."""
        symmetric_price = pricing_loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT",
            monthly_requests=100000,
        )
        asymmetric_price = pricing_loader.get_kms_hourly_price(
            key_spec="RSA_2048",
            monthly_requests=100000,
        )
        assert asymmetric_price > symmetric_price


class TestDirectorKMSMethods:
    """Tests for FluxDirector KMS methods."""

    def test_create_kms_key(self, director: FluxDirector) -> None:
        """Test creating a KMS key."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
            alias="alias/test-key",
            description="Test encryption key",
        )

        assert resource_id.startswith("arn:aws:kms:")
        assert ":key/" in resource_id

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.alias == "alias/test-key"
        assert resource.description == "Test encryption key"
        assert resource.kms_state == KMSKeyState.CREATING

    def test_create_kms_key_transitions_to_enabled(self, director: FluxDirector) -> None:
        """Test that a KMS key transitions from CREATING to ENABLED."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # KMS keys should transition to ENABLED within 1-5 seconds
        director.env.run(until=10)

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.kms_state == KMSKeyState.ENABLED
        assert resource.state == ResourceState.ACTIVE

    def test_disable_kms_key(self, director: FluxDirector) -> None:
        """Test disabling a KMS key."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED
        director.env.run(until=10)

        result = director.disable_kms_key(resource_id)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.kms_state == KMSKeyState.DISABLED
        assert resource.state == ResourceState.STOPPED

    def test_disable_non_enabled_key_fails(self, director: FluxDirector) -> None:
        """Test that disabling a non-ENABLED key fails."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Key is still CREATING
        result = director.disable_kms_key(resource_id)
        assert result is False

    def test_enable_kms_key(self, director: FluxDirector) -> None:
        """Test enabling a disabled KMS key."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED, then disable it
        director.env.run(until=10)
        director.disable_kms_key(resource_id)

        result = director.enable_kms_key(resource_id)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.kms_state == KMSKeyState.ENABLED
        assert resource.state == ResourceState.ACTIVE

    def test_enable_non_disabled_key_fails(self, director: FluxDirector) -> None:
        """Test that enabling a non-DISABLED key fails."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED
        director.env.run(until=10)

        # Try to enable an already ENABLED key
        result = director.enable_kms_key(resource_id)
        assert result is False

    def test_delete_kms_key_schedules_deletion(self, director: FluxDirector) -> None:
        """Test scheduling a KMS key for deletion."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED
        director.env.run(until=10)

        result = director.delete_kms_key(resource_id, pending_window_days=7)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.kms_state == KMSKeyState.PENDING_DELETION
        assert resource.state == ResourceState.DELETING
        assert resource.deletion_date is not None

    def test_delete_kms_key_from_disabled_state(self, director: FluxDirector) -> None:
        """Test that a disabled key can be scheduled for deletion."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED, then disable it
        director.env.run(until=10)
        director.disable_kms_key(resource_id)

        result = director.delete_kms_key(resource_id)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.kms_state == KMSKeyState.PENDING_DELETION

    def test_delete_pending_deletion_key_fails(self, director: FluxDirector) -> None:
        """Test that a key pending deletion cannot be deleted again."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED
        director.env.run(until=10)

        # Schedule for deletion
        director.delete_kms_key(resource_id)

        # Try to delete again
        result = director.delete_kms_key(resource_id)
        assert result is False

    def test_cancel_kms_key_deletion(self, director: FluxDirector) -> None:
        """Test canceling a scheduled KMS key deletion."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED
        director.env.run(until=10)

        # Schedule for deletion
        director.delete_kms_key(resource_id, pending_window_days=7)

        # Cancel deletion
        result = director.cancel_kms_key_deletion(resource_id)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.kms_state == KMSKeyState.DISABLED
        assert resource.state == ResourceState.STOPPED
        assert resource.deletion_date is None

    def test_cancel_deletion_non_pending_key_fails(self, director: FluxDirector) -> None:
        """Test that canceling deletion of a non-pending key fails."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for key to become ENABLED
        director.env.run(until=10)

        # Try to cancel deletion without scheduling
        result = director.cancel_kms_key_deletion(resource_id)
        assert result is False

    def test_delete_non_existent_key(self, director: FluxDirector) -> None:
        """Test deleting a non-existent key returns False."""
        result = director.delete_kms_key("arn:aws:kms:us-east-1:123456789012:key/nonexistent")
        assert result is False

    def test_create_asymmetric_key(self, director: FluxDirector) -> None:
        """Test creating an asymmetric KMS key."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
            key_spec="RSA_4096",
            key_usage="SIGN_VERIFY",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.key_spec == "RSA_4096"
        assert resource.key_usage == "SIGN_VERIFY"


class TestKMSSelector:
    """Tests for KMS resource selection."""

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting resources by type (kms)."""
        key = KMSKeyResource(
            id="key1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            kms_state=KMSKeyState.ENABLED,
        )
        world_state.add_resource(key)

        selected = select_resources(world_state, "resource_type=kms", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "kms"

    def test_select_by_tag(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by tag."""
        prod_key = KMSKeyResource(
            id="key1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "production"},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            kms_state=KMSKeyState.ENABLED,
        )

        dev_key = KMSKeyResource(
            id="key2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "development"},
            key_id="87654321-4321-4321-4321-210987654321",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/87654321-4321-4321-4321-210987654321",
            kms_state=KMSKeyState.ENABLED,
        )

        world_state.add_resource(prod_key)
        world_state.add_resource(dev_key)

        # Select production keys by tag
        selected = select_resources(world_state, "tag:Environment=production", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], KMSKeyResource)
        assert selected[0].tags["Environment"] == "production"

    def test_select_multiple_kms_keys(self, world_state: WorldState) -> None:
        """Test selecting multiple KMS keys."""
        key1 = KMSKeyResource(
            id="key1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            kms_state=KMSKeyState.ENABLED,
        )

        key2 = KMSKeyResource(
            id="key2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="87654321-4321-4321-4321-210987654321",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/87654321-4321-4321-4321-210987654321",
            kms_state=KMSKeyState.ENABLED,
        )

        world_state.add_resource(key1)
        world_state.add_resource(key2)

        # Select all KMS keys
        selected = select_resources(world_state, "resource_type=kms", 10)
        assert len(selected) == 2
        assert all(isinstance(r, KMSKeyResource) for r in selected)


class TestKMSObservers:
    """Tests for KMS support in observers."""

    def test_cur_kms_row(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR 2.0 observer generates a KMS line item with the expected rate."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            tags={},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            kms_state=KMSKeyState.ENABLED,
        )
        world_state.add_resource(key)

        ledger = IntervalLedger()
        ledger.record_change(key, start)
        ledger.close_all(end)
        CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        ).finalize()

        table = read_cur2_table(tmp_path)
        # KMS decomposes into 2 line items (key charge + requests, P4-F) --
        # both bill under the same product code and sum to the blended rate.
        assert table.num_rows == 2
        expected_rate = pricing_loader.get_kms_hourly_price(
            key_spec=key.key_spec,
            monthly_requests=key.monthly_requests,
            region="us-east-1",
        )
        assert sum(table.column("line_item_unblended_cost").to_pylist()) == pytest.approx(
            expected_rate
        )
        assert table.column("line_item_product_code").to_pylist() == ["AWSKMS", "AWSKMS"]

    def test_ground_truth_kms_cost(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks KMS cost changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
            kms_state=KMSKeyState.ENABLED,
        )

        world_state.add_resource(key)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(key, ResourceState.CREATING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1


class TestKMSStateTransitions:
    """Tests for KMS key state transitions."""

    def test_full_lifecycle_create_to_deleted(self, director: FluxDirector) -> None:
        """Test the full KMS key lifecycle from creation to deletion."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Initial state is CREATING
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        # Use a variable to avoid mypy narrowing issues
        current_state = resource.kms_state
        assert current_state == KMSKeyState.CREATING

        # Transition to ENABLED (within 5 seconds)
        director.env.run(until=10)
        current_state = resource.kms_state
        assert current_state == KMSKeyState.ENABLED

        # Disable the key
        director.disable_kms_key(resource_id)
        current_state = resource.kms_state
        assert current_state == KMSKeyState.DISABLED

        # Re-enable the key
        director.enable_kms_key(resource_id)
        current_state = resource.kms_state
        assert current_state == KMSKeyState.ENABLED

        # Schedule for deletion (7 day window = 7 hours in simulation)
        director.delete_kms_key(resource_id, pending_window_days=7)
        current_state = resource.kms_state
        assert current_state == KMSKeyState.PENDING_DELETION

        # Wait for deletion to complete (7 hours = 7 * 3600 seconds)
        director.env.run(until=10 + (7 * 3600) + 100)
        current_state = resource.kms_state
        assert current_state == KMSKeyState.DELETED
        assert resource.state == ResourceState.TERMINATED

    def test_state_transitions_recorded(self, director: FluxDirector) -> None:
        """Test that state transitions are properly recorded."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for ENABLED transition
        director.env.run(until=10)

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)

        # Should have CREATING and ENABLED transitions
        assert len(resource.state_transitions) >= 2
        states = [t.state for t in resource.state_transitions]
        assert KMSKeyState.CREATING in states
        assert KMSKeyState.ENABLED in states


class TestKMSIntegration:
    """Integration tests for KMS with full simulation."""

    def test_kms_director_creates_resource(self, director: FluxDirector) -> None:
        """Test director creates KMS key and adds to world state."""
        resource_id = director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
            alias="alias/test-key",
        )

        # Verify resource was created in world state
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, KMSKeyResource)
        assert resource.alias == "alias/test-key"

    def test_kms_key_transitions_to_enabled(self, director: FluxDirector) -> None:
        """Test KMS key transitions to ENABLED during simulation."""
        director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
            alias="alias/test-key",
        )

        # Run simulation to trigger state transitions
        director.env.run(until=10)

        # Verify resource transitioned to ENABLED
        keys = [r for r in director.world.resources.values() if isinstance(r, KMSKeyResource)]
        assert len(keys) == 1
        assert keys[0].kms_state == KMSKeyState.ENABLED

    def test_kms_cur_output(
        self, director: FluxDirector, tmp_path: Path, sample_scenario: ScenarioConfig
    ) -> None:
        """Test CUR 2.0 output is created for KMS key."""
        cur_observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=sample_scenario,
        )
        director.add_observer(cur_observer)

        director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Run the full simulation to trigger hour boundaries
        director.run()

        # Check CUR 2.0 output exists and bills the enabled key
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0
        assert set(table.column("line_item_product_code").to_pylist()) == {"AWSKMS"}

    def test_kms_ground_truth_state_change(self, director: FluxDirector, tmp_path: Path) -> None:
        """Test ground truth records for KMS state changes."""
        ground_truth_observer = GroundTruthObserver(
            tmp_path, director.world, director.pricing_loader
        )
        director.add_observer(ground_truth_observer)

        director.create_kms_key(
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to allow transitions
        director.env.run(until=60)

        ground_truth_observer.finalize()

        # Check ground truth file
        gt_files = list((tmp_path / "ground_truth").glob("*.jsonl"))
        assert len(gt_files) > 0

        with gt_files[0].open() as f:
            records = [json.loads(line) for line in f]

        # Should have state change records
        state_changes = [r for r in records if r.get("event_type") == "state_change"]
        assert len(state_changes) > 0

        # Check for KMS-specific fields
        kms_changes = [r for r in state_changes if r.get("resource_type") == "kms"]
        assert len(kms_changes) > 0


class TestKMSDecomposition:
    """Tests for KMS price decomposition into 2 structured LineItems."""

    @pytest.mark.parametrize(
        "key_spec", ["SYMMETRIC_DEFAULT", "RSA_2048", "RSA_4096", "ECC_NIST_P256"]
    )
    def test_price_kms_returns_two_line_items(
        self, pricing_loader: PricingLoader, key_spec: str
    ) -> None:
        """price_kms should return 2 real line items: key charge + requests."""
        from decimal import Decimal

        from curgen.pricing import LineItem

        items = pricing_loader.price_kms(
            key_spec=key_spec,
            monthly_requests=20000,
            region="us-east-1",
        )

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        key_item = items[0]
        assert key_item.usage_type == "us-east-1-KMS-Keys"
        assert key_item.unit == "Hrs"
        assert key_item.quantity == Decimal(1)

        requests = items[1]
        expected_requests = (
            "us-east-1-KMS-Requests-Asymmetric"
            if key_spec in ("RSA_2048", "RSA_4096", "ECC_NIST_P256")
            else "us-east-1-KMS-Requests"
        )
        assert requests.usage_type == expected_requests
        assert requests.unit == "Requests"
        assert requests.quantity == Decimal(20000) / Decimal("730")

    @pytest.mark.parametrize(
        "key_spec", ["SYMMETRIC_DEFAULT", "RSA_2048", "RSA_4096", "ECC_NIST_P256"]
    )
    def test_price_kms_matches_summing_wrapper(
        self, pricing_loader: PricingLoader, key_spec: str
    ) -> None:
        """get_kms_hourly_price must equal the sum of price_kms items."""
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_kms(
            key_spec=key_spec,
            monthly_requests=30000,
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_kms_hourly_price(
            key_spec=key_spec,
            monthly_requests=30000,
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9


class TestKMSGroundTruthCostRegression:
    """Regression guard: KMSKeyResource previously had no branch in
    `_get_hourly_cost` and silently cost $0.0 in ground truth."""

    def test_ground_truth_kms_cost_nonzero_and_matches_wrapper(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        key = KMSKeyResource(
            id="kms-gt-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="key-gt-test",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-gt-test",
            key_spec="SYMMETRIC_DEFAULT",
            monthly_requests=50000,
            # The director sets kms_state=ENABLED before notifying, and
            # is_billable() requires it. Without this the key stays CREATING
            # and correctly bills nothing -- this test previously passed only
            # because the observer decided billability from the base state.
            kms_state=KMSKeyState.ENABLED,
        )

        world_state.add_resource(key)

        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(key, ResourceState.PENDING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        gt_dir = tmp_path / "ground_truth"
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1

        events = [json.loads(line) for line in gt_files[0].read_text().splitlines() if line]
        assert len(events) == 1
        expected_cost = pricing_loader.get_kms_hourly_price(
            key_spec="SYMMETRIC_DEFAULT", monthly_requests=50000, region="us-east-1"
        )
        assert expected_cost > 0.0
        assert abs(events[0]["cost_delta"] - expected_cost) < 1e-9

    def test_get_hourly_cost_kms_matches_wrapper(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """_get_hourly_cost must have a real branch for KMSKeyResource, not fall through to 0.0."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )
        key = KMSKeyResource(
            id="kms-hourly-cost",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            key_id="key-hourly-cost",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-hourly-cost",
            key_spec="RSA_2048",
            monthly_requests=40000,
        )
        hourly_cost = observer._get_hourly_cost(key)
        expected = pricing_loader.get_kms_hourly_price(
            key_spec="RSA_2048", monthly_requests=40000, region="us-east-1"
        )
        assert hourly_cost > 0.0
        assert abs(hourly_cost - expected) < 1e-9
