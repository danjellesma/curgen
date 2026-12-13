"""Tests for Secrets Manager support in CURGen.

This module tests the Secrets Manager secret lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    ResourceState,
    SecretsManagerResource,
    SecretsManagerState,
    SecretsManagerStateTransition,
)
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


class TestSecretsManagerModel:
    """Tests for the SecretsManagerResource model."""

    def test_secretsmanager_resource_creation(self) -> None:
        """Test creating a SecretsManagerResource with required fields."""
        resource = SecretsManagerResource(
            id="arn:aws:secretsmanager:us-east-1:123456789012:secret:my-secret-abc123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            secret_id="my-secret-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:my-secret-abc123",
            secret_name="my-secret",
        )

        assert resource.resource_type == "secretsmanager"
        assert resource.secret_name == "my-secret"
        assert resource.secret_id == "my-secret-abc123"
        assert resource.rotation_enabled is False
        assert resource.monthly_api_calls == 10000
        assert resource.kms_key_id is None
        assert resource.secrets_state == SecretsManagerState.CREATING

    def test_secretsmanager_resource_with_rotation(self) -> None:
        """Test creating a SecretsManagerResource with rotation enabled."""
        resource = SecretsManagerResource(
            id="arn:aws:secretsmanager:us-east-1:123456789012:secret:rotated-secret-xyz789",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="rotated-secret-xyz789",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:rotated-secret-xyz789",
            secret_name="rotated-secret",
            rotation_enabled=True,
            monthly_api_calls=50000,
        )

        assert resource.rotation_enabled is True
        assert resource.monthly_api_calls == 50000

    def test_secretsmanager_resource_with_kms_key(self) -> None:
        """Test creating a SecretsManagerResource with custom KMS key."""
        resource = SecretsManagerResource(
            id="arn:aws:secretsmanager:us-east-1:123456789012:secret:encrypted-secret-def456",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="encrypted-secret-def456",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:encrypted-secret-def456",
            secret_name="encrypted-secret",
            kms_key_id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
        )

        assert resource.kms_key_id is not None
        assert "kms" in resource.kms_key_id

    def test_secrets_manager_state_enum(self) -> None:
        """Test SecretsManagerState enum values."""
        assert SecretsManagerState.CREATING.value == "creating"
        assert SecretsManagerState.ACTIVE.value == "active"
        assert SecretsManagerState.DELETING.value == "deleting"
        assert SecretsManagerState.DELETED.value == "deleted"

    def test_secrets_manager_state_transition_model(self) -> None:
        """Test SecretsManagerStateTransition model."""
        transition = SecretsManagerStateTransition(
            state=SecretsManagerState.ACTIVE,
            timestamp=datetime(2024, 1, 15, 12, 0, 0),
        )

        assert transition.state == SecretsManagerState.ACTIVE
        assert transition.timestamp == datetime(2024, 1, 15, 12, 0, 0)

    def test_secretsmanager_monthly_api_calls_validation(self) -> None:
        """Test monthly_api_calls field validation (ge=0)."""
        # Valid: zero api calls
        resource = SecretsManagerResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="test-secret-id",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:test-id",
            secret_name="test-secret",
            monthly_api_calls=0,
        )
        assert resource.monthly_api_calls == 0

        # Valid: high api calls
        resource = SecretsManagerResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="test-secret-id",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:test-id",
            secret_name="test-secret",
            monthly_api_calls=1000000,
        )
        assert resource.monthly_api_calls == 1000000

        # Invalid: negative api calls
        with pytest.raises(ValueError):
            SecretsManagerResource(
                id="test-id",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=datetime.now(),
                tags={},
                secret_id="test-secret-id",
                secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:test-id",
                secret_name="test-secret",
                monthly_api_calls=-100,
            )


class TestSecretsManagerPricing:
    """Tests for Secrets Manager pricing calculations."""

    def test_get_secretsmanager_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test Secrets Manager hourly price calculation."""
        # Test with default api calls
        price = pricing_loader.get_secretsmanager_hourly_price(monthly_api_calls=10000)
        assert price > 0.0

        # Price should include secret storage + API calls
        # $0.40/month for secret + API call costs

    def test_secretsmanager_price_scales_with_api_calls(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Test that Secrets Manager price increases with API calls."""
        price_low = pricing_loader.get_secretsmanager_hourly_price(monthly_api_calls=1000)
        price_medium = pricing_loader.get_secretsmanager_hourly_price(monthly_api_calls=50000)
        price_high = pricing_loader.get_secretsmanager_hourly_price(monthly_api_calls=100000)

        assert price_medium > price_low
        assert price_high > price_medium

    def test_secretsmanager_base_price_component(self, pricing_loader: PricingLoader) -> None:
        """Test that base secret storage price is included."""
        # Even with zero API calls, there should be a base price
        price_zero_calls = pricing_loader.get_secretsmanager_hourly_price(monthly_api_calls=0)
        assert price_zero_calls > 0.0

        # The base price should be approximately $0.40/month / 730 hours
        expected_base_hourly = 0.40 / 730.0
        # Allow some tolerance for floating point
        assert abs(price_zero_calls - expected_base_hourly) < 0.0001


class TestDirectorSecretsManagerMethods:
    """Tests for FluxDirector Secrets Manager methods."""

    def test_create_secret(self, director: FluxDirector) -> None:
        """Test creating a Secrets Manager secret."""
        resource_id = director.create_secret(
            secret_name="test-secret",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert resource_id.startswith("arn:aws:secretsmanager:")
        assert "test-secret" in resource_id

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        assert resource.secret_name == "test-secret"
        assert resource.secrets_state == SecretsManagerState.CREATING

    def test_create_secret_with_rotation(self, director: FluxDirector) -> None:
        """Test creating a Secrets Manager secret with rotation enabled."""
        resource_id = director.create_secret(
            secret_name="rotated-secret",
            account_id="123456789012",
            region="us-east-1",
            rotation_enabled=True,
            monthly_api_calls=25000,
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        assert resource.rotation_enabled is True
        assert resource.monthly_api_calls == 25000

    def test_create_secret_with_kms_key(self, director: FluxDirector) -> None:
        """Test creating a Secrets Manager secret with custom KMS key."""
        kms_key_id = "arn:aws:kms:us-east-1:123456789012:key/test-key"
        resource_id = director.create_secret(
            secret_name="encrypted-secret",
            account_id="123456789012",
            region="us-east-1",
            kms_key_id=kms_key_id,
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        assert resource.kms_key_id == kms_key_id

    def test_delete_secret(self, director: FluxDirector) -> None:
        """Test deleting a Secrets Manager secret."""
        # Create secret first
        resource_id = director.create_secret(
            secret_name="to-delete",
            account_id="123456789012",
            region="us-east-1",
        )

        # Manually set to ACTIVE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        resource.secrets_state = SecretsManagerState.ACTIVE

        # Delete should succeed
        result = director.delete_secret(resource_id)
        assert result is True

        # Verify state changed to DELETING
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        assert resource.secrets_state == SecretsManagerState.DELETING

    def test_delete_secret_non_existent(self, director: FluxDirector) -> None:
        """Test deleting a non-existent secret returns False."""
        result = director.delete_secret(
            "arn:aws:secretsmanager:us-east-1:123:secret:nonexistent-abc123"
        )
        assert result is False

    def test_delete_secret_not_active(self, director: FluxDirector) -> None:
        """Test deleting a secret that is not ACTIVE returns False."""
        # Create secret (starts in CREATING state)
        resource_id = director.create_secret(
            secret_name="not-active",
            account_id="123456789012",
            region="us-east-1",
        )

        # Try to delete while still in CREATING state
        result = director.delete_secret(resource_id)
        assert result is False

    def test_update_secret(self, director: FluxDirector) -> None:
        """Test updating a Secrets Manager secret's monthly API call volume."""
        resource_id = director.create_secret(
            secret_name="to-update",
            account_id="123456789012",
            region="us-east-1",
            monthly_api_calls=10000,
        )

        # Manually set to ACTIVE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        resource.secrets_state = SecretsManagerState.ACTIVE

        result = director.update_secret(resource_id, monthly_api_calls=50000)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)
        assert resource.monthly_api_calls == 50000
        assert resource.secrets_state == SecretsManagerState.ACTIVE

    def test_update_secret_non_existent(self, director: FluxDirector) -> None:
        """Test updating a non-existent secret returns False."""
        result = director.update_secret(
            "arn:aws:secretsmanager:us-east-1:123:secret:nonexistent-abc123",
            monthly_api_calls=50000,
        )
        assert result is False

    def test_update_secret_not_active(self, director: FluxDirector) -> None:
        """Test updating a secret that is not ACTIVE returns False."""
        # Create secret (starts in CREATING state)
        resource_id = director.create_secret(
            secret_name="not-active",
            account_id="123456789012",
            region="us-east-1",
        )

        result = director.update_secret(resource_id, monthly_api_calls=50000)
        assert result is False


class TestSecretsManagerSelector:
    """Tests for Secrets Manager resource selection."""

    def test_select_by_secret_name(self, world_state: WorldState) -> None:
        """Test selecting Secrets Manager secrets by name."""
        secret1 = SecretsManagerResource(
            id="secret1-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="db-credentials-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:db-credentials-abc123",
            secret_name="db-credentials",
        )
        secret1.secrets_state = SecretsManagerState.ACTIVE

        secret2 = SecretsManagerResource(
            id="secret2-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="api-key-xyz789",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:api-key-xyz789",
            secret_name="api-key",
        )
        secret2.secrets_state = SecretsManagerState.ACTIVE

        world_state.add_resource(secret1)
        world_state.add_resource(secret2)

        # Select by secret name
        selected = select_resources(world_state, "secret_name=db-credentials", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], SecretsManagerResource)
        assert selected[0].secret_name == "db-credentials"

    def test_select_by_rotation_enabled(self, world_state: WorldState) -> None:
        """Test selecting Secrets Manager secrets by rotation status."""
        secret1 = SecretsManagerResource(
            id="secret1-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="rotated-secret-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:rotated-abc123",
            secret_name="rotated-secret",
            rotation_enabled=True,
        )
        secret1.secrets_state = SecretsManagerState.ACTIVE

        secret2 = SecretsManagerResource(
            id="secret2-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="static-secret-xyz789",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:static-xyz789",
            secret_name="static-secret",
            rotation_enabled=False,
        )
        secret2.secrets_state = SecretsManagerState.ACTIVE

        world_state.add_resource(secret1)
        world_state.add_resource(secret2)

        # Select rotated secrets
        selected = select_resources(world_state, "rotation_enabled=true", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], SecretsManagerResource)
        assert selected[0].rotation_enabled is True

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting resources by type (secretsmanager)."""
        secret = SecretsManagerResource(
            id="secret-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="test-secret-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:test-abc123",
            secret_name="test-secret",
        )
        world_state.add_resource(secret)

        selected = select_resources(world_state, "resource_type=secretsmanager", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "secretsmanager"

    def test_select_by_secrets_state(self, world_state: WorldState) -> None:
        """Test selecting Secrets Manager secrets by state."""
        secret1 = SecretsManagerResource(
            id="secret1-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="active-secret-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:active-abc123",
            secret_name="active-secret",
        )
        secret1.secrets_state = SecretsManagerState.ACTIVE

        secret2 = SecretsManagerResource(
            id="secret2-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime.now(),
            tags={},
            secret_id="creating-secret-xyz789",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:creating-xyz789",
            secret_name="creating-secret",
        )
        secret2.secrets_state = SecretsManagerState.CREATING

        world_state.add_resource(secret1)
        world_state.add_resource(secret2)

        # Select active secrets
        selected = select_resources(world_state, "secrets_state=active", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], SecretsManagerResource)
        assert selected[0].secrets_state == SecretsManagerState.ACTIVE


class TestSecretsManagerObservers:
    """Tests for Secrets Manager support in observers."""

    def test_cur_secret_row(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR2 observer generates a Secrets Manager line item."""
        secret = SecretsManagerResource(
            id="arn:aws:secretsmanager:us-east-1:123456789012:secret:test-secret-abc123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="test-secret-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:test-secret-abc123",
            secret_name="test-secret",
            monthly_api_calls=10000,
        )
        secret.secrets_state = SecretsManagerState.ACTIVE

        world_state.add_resource(secret)

        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        ledger = IntervalLedger()
        ledger.record_change(secret, start)
        ledger.close_all(end)

        observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        )
        observer.finalize()

        table = read_cur2_table(tmp_path)
        # Secrets Manager decomposes into 2 line items (flat Secret charge +
        # APIRequests, P4-F); APIRequests is zero-cost with no configured calls.
        assert table.num_rows == 2
        assert table.column("line_item_resource_id").to_pylist() == [secret.id, secret.id]
        costs = table.column("line_item_unblended_cost").to_pylist()
        assert sum(costs) > 0
        assert all(cost >= 0 for cost in costs)

    def test_ground_truth_secret_cost(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks Secrets Manager cost changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        secret = SecretsManagerResource(
            id="arn:aws:secretsmanager:us-east-1:123456789012:secret:cost-secret-abc123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="cost-secret-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:cost-secret-abc123",
            secret_name="cost-secret",
            monthly_api_calls=10000,
        )

        world_state.add_resource(secret)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(secret, ResourceState.CREATING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1


class TestSecretsManagerStateTransitions:
    """Tests for Secrets Manager state transitions."""

    def test_state_transitions_recorded(self, director: FluxDirector) -> None:
        """Test that state transitions are properly recorded."""
        resource_id = director.create_secret(
            secret_name="transition-test",
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)

        # Should have at least one transition (CREATING)
        assert len(resource.state_transitions) >= 1
        assert resource.state_transitions[0].state == SecretsManagerState.CREATING

    def test_creating_to_active_transition(self) -> None:
        """Test CREATING to ACTIVE state transition."""
        secret = SecretsManagerResource(
            id="transition-test-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime.now(),
            tags={},
            secret_id="transition-test-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:transition-abc123",
            secret_name="transition-test",
            secrets_state=SecretsManagerState.CREATING,
        )

        # Add initial transition
        secret.state_transitions.append(
            SecretsManagerStateTransition(
                state=SecretsManagerState.CREATING,
                timestamp=datetime(2024, 1, 15, 12, 0, 0),
            )
        )

        # Transition to ACTIVE
        secret.secrets_state = SecretsManagerState.ACTIVE
        secret.state = ResourceState.ACTIVE
        secret.state_transitions.append(
            SecretsManagerStateTransition(
                state=SecretsManagerState.ACTIVE,
                timestamp=datetime(2024, 1, 15, 12, 0, 5),
            )
        )

        assert len(secret.state_transitions) == 2
        assert secret.state_transitions[0].state == SecretsManagerState.CREATING
        assert secret.state_transitions[1].state == SecretsManagerState.ACTIVE

    def test_active_to_deleting_to_deleted_transition(self) -> None:
        """Test ACTIVE to DELETING to DELETED state transition."""
        secret = SecretsManagerResource(
            id="delete-test-arn",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            secret_id="delete-test-abc123",
            secret_arn="arn:aws:secretsmanager:us-east-1:123456789012:secret:delete-abc123",
            secret_name="delete-test",
            secrets_state=SecretsManagerState.ACTIVE,
        )

        # Transition to DELETING
        secret.secrets_state = SecretsManagerState.DELETING
        secret.state = ResourceState.DELETING
        secret.state_transitions.append(
            SecretsManagerStateTransition(
                state=SecretsManagerState.DELETING,
                timestamp=datetime(2024, 1, 15, 12, 0, 0),
            )
        )

        # Transition to DELETED
        secret.secrets_state = SecretsManagerState.DELETED
        secret.state = ResourceState.TERMINATED
        secret.state_transitions.append(
            SecretsManagerStateTransition(
                state=SecretsManagerState.DELETED,
                timestamp=datetime(2024, 1, 15, 12, 0, 5),
            )
        )

        assert len(secret.state_transitions) == 2
        assert secret.state_transitions[0].state == SecretsManagerState.DELETING
        assert secret.state_transitions[1].state == SecretsManagerState.DELETED
        assert secret.state == ResourceState.TERMINATED


class TestSecretsManagerResourceId:
    """Tests for Secrets Manager resource ID and ARN handling."""

    def test_secret_arn_format(self, director: FluxDirector) -> None:
        """Test that secret ARN follows AWS format."""
        resource_id = director.create_secret(
            secret_name="arn-format-test",
            account_id="123456789012",
            region="us-east-1",
        )

        # ARN should follow format: arn:aws:secretsmanager:region:account:secret:name-suffix
        assert resource_id.startswith("arn:aws:secretsmanager:us-east-1:123456789012:secret:")
        assert "arn-format-test" in resource_id

    def test_secret_id_extraction(self, director: FluxDirector) -> None:
        """Test that secret_id is correctly extracted from ARN."""
        resource_id = director.create_secret(
            secret_name="id-extraction-test",
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, SecretsManagerResource)

        # secret_id should be the part after :secret:
        expected_id = resource_id.split(":secret:")[-1]
        assert resource.secret_id == expected_id

    def test_multiple_secrets_unique_arns(self, director: FluxDirector) -> None:
        """Test that multiple secrets with same name get unique ARNs."""
        # Create multiple secrets with similar names
        arns = []
        for _ in range(3):
            arn = director.create_secret(
                secret_name="duplicate-name",
                account_id="123456789012",
                region="us-east-1",
            )
            arns.append(arn)

        # All ARNs should be unique
        assert len(set(arns)) == 3


class TestSecretsManagerDecomposition:
    """Tests for Secrets Manager price decomposition into 2 structured LineItems."""

    def test_price_secretsmanager_returns_two_line_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        """price_secretsmanager should return 2 real line items: secret + API calls."""
        from decimal import Decimal

        from curgen.pricing import LineItem

        items = pricing_loader.price_secretsmanager(
            monthly_api_calls=50000,
            region="us-east-1",
        )

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        secret = items[0]
        assert secret.usage_type == "USE1-AWSSecretsManager-Secrets"
        assert secret.unit == "Hrs"
        assert secret.quantity == Decimal(1)

        api = items[1]
        assert api.usage_type == "USE1-AWSSecretsManagerAPIRequest"
        assert api.unit == "Requests"
        assert api.quantity == Decimal(50000) / Decimal("730")

    def test_price_secretsmanager_matches_summing_wrapper(
        self, pricing_loader: PricingLoader
    ) -> None:
        """get_secretsmanager_hourly_price must equal the sum of price_secretsmanager items."""
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_secretsmanager(
            monthly_api_calls=100000,
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_secretsmanager_hourly_price(
            monthly_api_calls=100000,
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9


class TestSecretsManagerScenarioExecution:
    """Tests for Secrets Manager scripted-event execution."""

    def test_update_secrets_scripted_event(self, tmp_path: Path) -> None:
        """Test updating Secrets Manager secrets via scripted events."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 5,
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
                    "action": "create_secrets",
                    "count": 1,
                    "secret_name": "scripted-secret",
                    "monthly_api_calls": 10000,
                },
                # Updating at hour 2 (rather than hour 1) leaves the secret's
                # post-creation, pre-update interval spanning a full billed
                # hour (hour 1): the CREATING -> ACTIVE transition finishes a
                # few seconds into hour 0, and a mid-hour start never bills
                # its landing hour (see _expand_to_hourly), so hour 0 itself
                # is never billed regardless of when the update lands.
                {
                    "hour": 2,
                    "action": "update_secrets",
                    "count": 1,
                    "selector": "resource_type=secretsmanager",
                    "monthly_api_calls": 75000,
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        cur_observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
        director.add_observer(cur_observer)

        director.run()

        secrets = [
            r for r in director.world.resources.values() if isinstance(r, SecretsManagerResource)
        ]
        assert len(secrets) == 1
        assert secrets[0].monthly_api_calls == 75000
        assert director.total_events_executed == 2

        # The billing interval must split at the update, not retroactively
        # reprice earlier hours: verify the CUR output shows two distinct
        # APIRequests costs (pre- and post-update volume) for this secret.
        table = read_cur2_table(tmp_path)
        secret_id = secrets[0].id
        rows = [
            (row["line_item_usage_start_date"], row["line_item_unblended_cost"])
            for row in table.to_pylist()
            if row["line_item_resource_id"] == secret_id
            and row["line_item_usage_type"].endswith("AWSSecretsManagerAPIRequest")
        ]
        assert len(rows) > 0
        distinct_costs = {cost for _, cost in rows}
        assert len(distinct_costs) == 2, (
            f"Expected exactly 2 distinct APIRequests costs (pre/post update), got {distinct_costs}"
        )
        update_boundary = datetime(2024, 1, 15, 2, 0, 0, tzinfo=UTC)
        pre_update_costs = {cost for start, cost in rows if start < update_boundary}
        post_update_costs = {cost for start, cost in rows if start >= update_boundary}
        assert pre_update_costs and post_update_costs
        assert pre_update_costs != post_update_costs
        assert min(pre_update_costs) < min(post_update_costs)
