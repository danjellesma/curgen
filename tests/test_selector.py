"""Tests for the resource selector module.

This module contains comprehensive tests for the selector functionality including
pattern parsing, multi-condition selectors, empty results handling, invalid
syntax error handling, case sensitivity, special characters, and various
resource type selectors.
"""

from datetime import datetime

import pytest

from curgen.models import (
    APIGatewayResource,
    APIGatewayState,
    DynamoDBBillingMode,
    DynamoDBResource,
    DynamoDBTableClass,
    EBSResource,
    EBSState,
    EC2Resource,
    ELBResource,
    KMSKeyResource,
    KMSKeyState,
    LambdaResource,
    LambdaState,
    RDSResource,
    RDSState,
    ResourceState,
    S3BucketResource,
    S3BucketState,
    S3StorageClass,
)
from curgen.selector import (
    VALID_SELECTOR_KEYS,
    _matches_selector,
    _parse_selector,
    select_resources,
)
from curgen.world import WorldState


@pytest.fixture
def world_state() -> WorldState:
    """Create a world state for tests."""
    return WorldState(seed=42)


# ==============================================================================
# Pattern Parsing Tests
# ==============================================================================


class TestParseSelector:
    """Tests for _parse_selector function."""

    def test_parse_simple_selector(self) -> None:
        """Test parsing a simple key=value selector."""
        key, value = _parse_selector("instance_type=m5.large")
        assert key == "instance_type"
        assert value == "m5.large"

    def test_parse_selector_with_tag_prefix(self) -> None:
        """Test parsing a selector with tag: prefix."""
        key, value = _parse_selector("tag:Environment=production")
        assert key == "tag:Environment"
        assert value == "production"

    def test_parse_selector_with_whitespace(self) -> None:
        """Test parsing a selector with whitespace around equals sign."""
        key, value = _parse_selector("  instance_type  =  t3.micro  ")
        assert key == "instance_type"
        assert value == "t3.micro"

    def test_parse_selector_with_multiple_equals(self) -> None:
        """Test parsing a selector with multiple equals signs (value contains =)."""
        key, value = _parse_selector("tag:Formula=a=b+c")
        assert key == "tag:Formula"
        assert value == "a=b+c"

    def test_parse_selector_invalid_format_no_equals(self) -> None:
        """Test that parsing a selector without equals raises ValueError."""
        with pytest.raises(ValueError) as excinfo:
            _parse_selector("instance_type_m5.large")
        assert "Invalid selector format" in str(excinfo.value)
        assert "Expected 'key=value'" in str(excinfo.value)

    def test_parse_selector_empty_key(self) -> None:
        """Test parsing a selector with empty key."""
        key, value = _parse_selector("=value")
        assert key == ""
        assert value == "value"

    def test_parse_selector_empty_value(self) -> None:
        """Test parsing a selector with empty value."""
        key, value = _parse_selector("key=")
        assert key == "key"
        assert value == ""


# ==============================================================================
# EC2 Instance Type Selector Tests
# ==============================================================================


class TestEC2InstanceTypeSelector:
    """Tests for EC2 instance_type selector."""

    def test_select_by_instance_type(self, world_state: WorldState) -> None:
        """Test selecting EC2 instances by instance type."""
        ec2_m5 = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="m5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        ec2_t3 = EC2Resource(
            id="i-002",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )

        world_state.add_resource(ec2_m5)
        world_state.add_resource(ec2_t3)

        selected = select_resources(world_state, "instance_type=m5.large", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-001"

    def test_instance_type_selector_non_ec2_returns_false(self, world_state: WorldState) -> None:
        """Test that instance_type selector does not match non-EC2 resources."""
        dynamodb_table = DynamoDBResource(
            id="table-001",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="test-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/test-table",
        )
        world_state.add_resource(dynamodb_table)

        selected = select_resources(world_state, "instance_type=m5.large", 10)
        assert len(selected) == 0


# ==============================================================================
# State Selector Tests
# ==============================================================================


class TestStateSelector:
    """Tests for state selector."""

    def test_select_by_running_state(self, world_state: WorldState) -> None:
        """Test selecting resources by running state."""
        running_instance = EC2Resource(
            id="i-running",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        stopped_instance = EC2Resource(
            id="i-stopped",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.STOPPED,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )

        world_state.add_resource(running_instance)
        world_state.add_resource(stopped_instance)

        selected = select_resources(world_state, "state=running", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-running"

    def test_select_by_stopped_state(self, world_state: WorldState) -> None:
        """Test selecting resources by stopped state."""
        running_instance = EC2Resource(
            id="i-running",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        stopped_instance = EC2Resource(
            id="i-stopped",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.STOPPED,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )

        world_state.add_resource(running_instance)
        world_state.add_resource(stopped_instance)

        selected = select_resources(world_state, "state=stopped", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-stopped"


# ==============================================================================
# Tag Selector Tests
# ==============================================================================


class TestTagSelector:
    """Tests for tag selectors."""

    def test_select_by_tag_name(self, world_state: WorldState) -> None:
        """Test selecting resources by tag Name."""
        web_server = EC2Resource(
            id="i-web",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Name": "web-server", "Environment": "production"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        db_server = EC2Resource(
            id="i-db",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Name": "db-server", "Environment": "production"},
            instance_type="r5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )

        world_state.add_resource(web_server)
        world_state.add_resource(db_server)

        selected = select_resources(world_state, "tag:Name=web-server", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-web"

    def test_select_by_tag_environment(self, world_state: WorldState) -> None:
        """Test selecting resources by Environment tag."""
        prod_server = EC2Resource(
            id="i-prod",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Environment": "production"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        dev_server = EC2Resource(
            id="i-dev",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Environment": "development"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )

        world_state.add_resource(prod_server)
        world_state.add_resource(dev_server)

        selected = select_resources(world_state, "tag:Environment=production", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-prod"

    def test_tag_not_found(self, world_state: WorldState) -> None:
        """Test selecting by tag that does not exist on resource."""
        instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Name": "test"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(instance)

        selected = select_resources(world_state, "tag:NonExistent=value", 10)
        assert len(selected) == 0


# ==============================================================================
# Resource Type Selector Tests
# ==============================================================================


class TestResourceTypeSelector:
    """Tests for resource_type selector."""

    def test_select_ec2_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting EC2 resources by resource_type."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        dynamodb_table = DynamoDBResource(
            id="table-001",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="test-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/test-table",
        )

        world_state.add_resource(ec2_instance)
        world_state.add_resource(dynamodb_table)

        selected = select_resources(world_state, "resource_type=ec2", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-001"

    def test_select_dynamodb_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting DynamoDB tables by resource_type."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        dynamodb_table = DynamoDBResource(
            id="table-001",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="test-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/test-table",
        )

        world_state.add_resource(ec2_instance)
        world_state.add_resource(dynamodb_table)

        selected = select_resources(world_state, "resource_type=dynamodb", 10)
        assert len(selected) == 1
        assert selected[0].id == "table-001"


# ==============================================================================
# All Selector and None Tests
# ==============================================================================


class TestAllSelector:
    """Tests for 'all' selector and None selector."""

    def test_select_all_active_resources(self, world_state: WorldState) -> None:
        """Test selecting all active resources with 'all' selector."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        dynamodb_table = DynamoDBResource(
            id="table-001",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="test-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/test-table",
        )

        world_state.add_resource(ec2_instance)
        world_state.add_resource(dynamodb_table)

        selected = select_resources(world_state, "all", 10)
        assert len(selected) == 2

    def test_select_none_selector_returns_all(self, world_state: WorldState) -> None:
        """Test that None selector returns all active resources."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, None, 10)
        assert len(selected) == 1

    def test_all_case_insensitive(self, world_state: WorldState) -> None:
        """Test that 'ALL' (uppercase) works as expected."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "ALL", 10)
        assert len(selected) == 1


# ==============================================================================
# Empty Results and Count Limit Tests
# ==============================================================================


class TestEmptyResultsAndCountLimit:
    """Tests for empty results handling and count limit."""

    def test_empty_world_state(self, world_state: WorldState) -> None:
        """Test selecting from empty world state."""
        selected = select_resources(world_state, "instance_type=m5.large", 10)
        assert len(selected) == 0

    def test_no_matching_resources(self, world_state: WorldState) -> None:
        """Test selecting when no resources match the selector."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "instance_type=m5.xlarge", 10)
        assert len(selected) == 0

    def test_count_limit_respected(self, world_state: WorldState) -> None:
        """Test that count limit is respected."""
        for i in range(5):
            instance = EC2Resource(
                id=f"i-{i:03d}",
                resource_type="ec2",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.RUNNING,
                created_at=datetime(2024, 1, 15, 12, 0, 0),
                tags={},
                instance_type="t3.micro",
                launch_time=datetime(2024, 1, 15, 12, 0, 0),
            )
            world_state.add_resource(instance)

        selected = select_resources(world_state, "instance_type=t3.micro", 3)
        assert len(selected) == 3

    def test_count_limit_zero(self, world_state: WorldState) -> None:
        """Test that count=0 returns empty list."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, None, 0)
        assert len(selected) == 0


# ==============================================================================
# Terminated Resources Exclusion Tests
# ==============================================================================


class TestTerminatedResourcesExclusion:
    """Tests for exclusion of terminated resources."""

    def test_terminated_resources_excluded(self, world_state: WorldState) -> None:
        """Test that terminated resources are excluded from selection."""
        running_instance = EC2Resource(
            id="i-running",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        terminated_instance = EC2Resource(
            id="i-terminated",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.TERMINATED,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )

        world_state.add_resource(running_instance)
        world_state.add_resource(terminated_instance)

        selected = select_resources(world_state, "instance_type=t3.micro", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-running"


# ==============================================================================
# Invalid Selector Syntax Tests
# ==============================================================================


class TestInvalidSelectorSyntax:
    """Tests for invalid selector syntax handling."""

    def test_invalid_selector_no_equals(self, world_state: WorldState) -> None:
        """Test that selector without equals raises ValueError."""
        with pytest.raises(ValueError) as excinfo:
            select_resources(world_state, "instance_type_missing_equals", 10)
        assert "Invalid selector format" in str(excinfo.value)

    def test_selector_raises_for_empty_string(self, world_state: WorldState) -> None:
        """Test that empty string selector raises ValueError."""
        with pytest.raises(ValueError):
            select_resources(world_state, "", 10)


# ==============================================================================
# Case Sensitivity Tests
# ==============================================================================


class TestCaseSensitivity:
    """Tests for case sensitivity in selectors."""

    def test_instance_type_is_case_sensitive(self, world_state: WorldState) -> None:
        """Test that instance_type selector is case sensitive."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="m5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        # Should not match with different case
        selected = select_resources(world_state, "instance_type=M5.LARGE", 10)
        assert len(selected) == 0

    def test_tag_value_is_case_sensitive(self, world_state: WorldState) -> None:
        """Test that tag values are case sensitive."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Environment": "Production"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        # Should not match with different case
        selected = select_resources(world_state, "tag:Environment=production", 10)
        assert len(selected) == 0

        # Should match with correct case
        selected = select_resources(world_state, "tag:Environment=Production", 10)
        assert len(selected) == 1


# ==============================================================================
# Special Characters in Values Tests
# ==============================================================================


class TestSpecialCharactersInValues:
    """Tests for special characters in selector values."""

    def test_tag_value_with_hyphen(self, world_state: WorldState) -> None:
        """Test selecting by tag value containing hyphens."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Name": "web-server-prod-01"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "tag:Name=web-server-prod-01", 10)
        assert len(selected) == 1

    def test_tag_value_with_underscore(self, world_state: WorldState) -> None:
        """Test selecting by tag value containing underscores."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Application": "my_app_v2"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "tag:Application=my_app_v2", 10)
        assert len(selected) == 1

    def test_tag_value_with_colon(self, world_state: WorldState) -> None:
        """Test selecting by tag value containing colons."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"aws:cloudformation:stack-name": "my-stack"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "tag:aws:cloudformation:stack-name=my-stack", 10)
        assert len(selected) == 1


# ==============================================================================
# Deterministic Ordering Tests
# ==============================================================================


class TestDeterministicOrdering:
    """Tests for deterministic ordering of selected resources."""

    def test_resources_sorted_by_id(self, world_state: WorldState) -> None:
        """Test that selected resources are sorted by ID."""
        # Add resources in non-sorted order
        for resource_id in ["i-003", "i-001", "i-002"]:
            instance = EC2Resource(
                id=resource_id,
                resource_type="ec2",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.RUNNING,
                created_at=datetime(2024, 1, 15, 12, 0, 0),
                tags={},
                instance_type="t3.micro",
                launch_time=datetime(2024, 1, 15, 12, 0, 0),
            )
            world_state.add_resource(instance)

        selected = select_resources(world_state, None, 10)
        assert len(selected) == 3
        assert selected[0].id == "i-001"
        assert selected[1].id == "i-002"
        assert selected[2].id == "i-003"


# ==============================================================================
# ELB Selector Tests
# ==============================================================================


class TestELBSelectors:
    """Tests for ELB-specific selectors."""

    def test_select_by_lb_type(self, world_state: WorldState) -> None:
        """Test selecting ELB by lb_type."""
        alb = ELBResource(
            id="elb-alb",
            resource_type="elb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/my-alb/123",
            load_balancer_name="my-alb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="my-alb-123.us-east-1.elb.amazonaws.com",
        )
        nlb = ELBResource(
            id="elb-nlb",
            resource_type="elb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/net/my-nlb/456",
            load_balancer_name="my-nlb",
            lb_type="network",
            scheme="internal",
            dns_name="my-nlb-456.us-east-1.elb.amazonaws.com",
        )

        world_state.add_resource(alb)
        world_state.add_resource(nlb)

        selected = select_resources(world_state, "lb_type=application", 10)
        assert len(selected) == 1
        assert selected[0].id == "elb-alb"

    def test_select_by_scheme(self, world_state: WorldState) -> None:
        """Test selecting ELB by scheme."""
        public_elb = ELBResource(
            id="elb-public",
            resource_type="elb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/public/123",
            load_balancer_name="public",
            lb_type="application",
            scheme="internet-facing",
            dns_name="public-123.us-east-1.elb.amazonaws.com",
        )
        internal_elb = ELBResource(
            id="elb-internal",
            resource_type="elb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/internal/456",
            load_balancer_name="internal",
            lb_type="application",
            scheme="internal",
            dns_name="internal-456.us-east-1.elb.amazonaws.com",
        )

        world_state.add_resource(public_elb)
        world_state.add_resource(internal_elb)

        selected = select_resources(world_state, "scheme=internal", 10)
        assert len(selected) == 1
        assert selected[0].id == "elb-internal"


# ==============================================================================
# EBS Selector Tests
# ==============================================================================


class TestEBSSelectors:
    """Tests for EBS-specific selectors."""

    def test_select_by_volume_type(self, world_state: WorldState) -> None:
        """Test selecting EBS volumes by volume_type."""
        gp3_volume = EBSResource(
            id="vol-gp3",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            volume_type="gp3",
            size_gb=100,
            ebs_state=EBSState.AVAILABLE,
        )
        io2_volume = EBSResource(
            id="vol-io2",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            volume_type="io2",
            size_gb=500,
            iops=10000,
            ebs_state=EBSState.IN_USE,
        )

        world_state.add_resource(gp3_volume)
        world_state.add_resource(io2_volume)

        selected = select_resources(world_state, "volume_type=gp3", 10)
        assert len(selected) == 1
        assert selected[0].id == "vol-gp3"

    def test_select_by_ebs_state(self, world_state: WorldState) -> None:
        """Test selecting EBS volumes by ebs_state."""
        available_volume = EBSResource(
            id="vol-available",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            volume_type="gp3",
            size_gb=100,
            ebs_state=EBSState.AVAILABLE,
        )
        in_use_volume = EBSResource(
            id="vol-in-use",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            volume_type="gp3",
            size_gb=100,
            ebs_state=EBSState.IN_USE,
        )

        world_state.add_resource(available_volume)
        world_state.add_resource(in_use_volume)

        selected = select_resources(world_state, "ebs_state=available", 10)
        assert len(selected) == 1
        assert selected[0].id == "vol-available"


# ==============================================================================
# Lambda Selector Tests
# ==============================================================================


class TestLambdaSelectors:
    """Tests for Lambda-specific selectors."""

    def test_select_by_runtime(self, world_state: WorldState) -> None:
        """Test selecting Lambda functions by runtime."""
        python_lambda = LambdaResource(
            id="lambda-python",
            resource_type="lambda",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            function_name="python-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:python-func",
            runtime="python3.12",
            memory_mb=256,
            lambda_state=LambdaState.ACTIVE,
        )
        node_lambda = LambdaResource(
            id="lambda-node",
            resource_type="lambda",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            function_name="node-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:node-func",
            runtime="nodejs20.x",
            memory_mb=512,
            lambda_state=LambdaState.ACTIVE,
        )

        world_state.add_resource(python_lambda)
        world_state.add_resource(node_lambda)

        selected = select_resources(world_state, "runtime=python3.12", 10)
        assert len(selected) == 1
        assert selected[0].id == "lambda-python"

    def test_select_by_memory_mb(self, world_state: WorldState) -> None:
        """Test selecting Lambda functions by memory_mb."""
        small_lambda = LambdaResource(
            id="lambda-small",
            resource_type="lambda",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            function_name="small-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:small-func",
            runtime="python3.12",
            memory_mb=256,
            lambda_state=LambdaState.ACTIVE,
        )
        large_lambda = LambdaResource(
            id="lambda-large",
            resource_type="lambda",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            function_name="large-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:large-func",
            runtime="python3.12",
            memory_mb=1024,
            lambda_state=LambdaState.ACTIVE,
        )

        world_state.add_resource(small_lambda)
        world_state.add_resource(large_lambda)

        selected = select_resources(world_state, "memory_mb=1024", 10)
        assert len(selected) == 1
        assert selected[0].id == "lambda-large"


# ==============================================================================
# DynamoDB Selector Tests
# ==============================================================================


class TestDynamoDBSelectors:
    """Tests for DynamoDB-specific selectors."""

    def test_select_by_billing_mode(self, world_state: WorldState) -> None:
        """Test selecting DynamoDB tables by billing mode."""
        provisioned_table = DynamoDBResource(
            id="table-provisioned",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="provisioned-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/provisioned-table",
            billing_mode=DynamoDBBillingMode.PROVISIONED,
        )
        on_demand_table = DynamoDBResource(
            id="table-on-demand",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="on-demand-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/on-demand-table",
            billing_mode=DynamoDBBillingMode.PAY_PER_REQUEST,
        )

        world_state.add_resource(provisioned_table)
        world_state.add_resource(on_demand_table)

        selected = select_resources(world_state, "billing_mode=PAY_PER_REQUEST", 10)
        assert len(selected) == 1
        assert selected[0].id == "table-on-demand"

    def test_select_by_table_class(self, world_state: WorldState) -> None:
        """Test selecting DynamoDB tables by table_class."""
        standard_table = DynamoDBResource(
            id="table-standard",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="standard-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/standard-table",
            table_class=DynamoDBTableClass.STANDARD,
        )
        ia_table = DynamoDBResource(
            id="table-ia",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="ia-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/ia-table",
            table_class=DynamoDBTableClass.STANDARD_IA,
        )

        world_state.add_resource(standard_table)
        world_state.add_resource(ia_table)

        selected = select_resources(world_state, "table_class=STANDARD_IA", 10)
        assert len(selected) == 1
        assert selected[0].id == "table-ia"


# ==============================================================================
# RDS Selector Tests
# ==============================================================================


class TestRDSSelectors:
    """Tests for RDS-specific selectors."""

    def test_select_by_engine(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by engine."""
        mysql_rds = RDSResource(
            id="rds-mysql",
            resource_type="rds",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            db_instance_identifier="mysql-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:mysql-db",
            db_instance_class="db.m5.large",
            engine="mysql",
            rds_state=RDSState.AVAILABLE,
        )
        postgres_rds = RDSResource(
            id="rds-postgres",
            resource_type="rds",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            db_instance_identifier="postgres-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:postgres-db",
            db_instance_class="db.m5.large",
            engine="postgres",
            rds_state=RDSState.AVAILABLE,
        )

        world_state.add_resource(mysql_rds)
        world_state.add_resource(postgres_rds)

        selected = select_resources(world_state, "engine=postgres", 10)
        assert len(selected) == 1
        assert selected[0].id == "rds-postgres"

    def test_select_by_multi_az(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by multi_az."""
        single_az = RDSResource(
            id="rds-single",
            resource_type="rds",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            db_instance_identifier="single-az-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:single-az-db",
            db_instance_class="db.m5.large",
            engine="mysql",
            multi_az=False,
            rds_state=RDSState.AVAILABLE,
        )
        multi_az = RDSResource(
            id="rds-multi",
            resource_type="rds",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            db_instance_identifier="multi-az-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:multi-az-db",
            db_instance_class="db.m5.large",
            engine="mysql",
            multi_az=True,
            rds_state=RDSState.AVAILABLE,
        )

        world_state.add_resource(single_az)
        world_state.add_resource(multi_az)

        selected = select_resources(world_state, "multi_az=true", 10)
        assert len(selected) == 1
        assert selected[0].id == "rds-multi"


# ==============================================================================
# S3 Selector Tests
# ==============================================================================


class TestS3Selectors:
    """Tests for S3-specific selectors."""

    def test_select_by_storage_class(self, world_state: WorldState) -> None:
        """Test selecting S3 buckets by storage_class."""
        standard_bucket = S3BucketResource(
            id="bucket-standard",
            resource_type="s3",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            bucket_name="my-standard-bucket",
            bucket_arn="arn:aws:s3:::my-standard-bucket",
            storage_class=S3StorageClass.STANDARD,
            s3_state=S3BucketState.ACTIVE,
        )
        glacier_bucket = S3BucketResource(
            id="bucket-glacier",
            resource_type="s3",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            bucket_name="my-glacier-bucket",
            bucket_arn="arn:aws:s3:::my-glacier-bucket",
            storage_class=S3StorageClass.GLACIER,
            s3_state=S3BucketState.ACTIVE,
        )

        world_state.add_resource(standard_bucket)
        world_state.add_resource(glacier_bucket)

        selected = select_resources(world_state, "storage_class=GLACIER", 10)
        assert len(selected) == 1
        assert selected[0].id == "bucket-glacier"

    def test_select_by_versioning_enabled(self, world_state: WorldState) -> None:
        """Test selecting S3 buckets by versioning_enabled."""
        versioned_bucket = S3BucketResource(
            id="bucket-versioned",
            resource_type="s3",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            bucket_name="versioned-bucket",
            bucket_arn="arn:aws:s3:::versioned-bucket",
            versioning_enabled=True,
            s3_state=S3BucketState.ACTIVE,
        )
        unversioned_bucket = S3BucketResource(
            id="bucket-unversioned",
            resource_type="s3",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            bucket_name="unversioned-bucket",
            bucket_arn="arn:aws:s3:::unversioned-bucket",
            versioning_enabled=False,
            s3_state=S3BucketState.ACTIVE,
        )

        world_state.add_resource(versioned_bucket)
        world_state.add_resource(unversioned_bucket)

        selected = select_resources(world_state, "versioning_enabled=true", 10)
        assert len(selected) == 1
        assert selected[0].id == "bucket-versioned"


# ==============================================================================
# KMS Selector Tests
# ==============================================================================


class TestKMSSelectors:
    """Tests for KMS-specific selectors."""

    def test_select_by_key_id(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by key_id."""
        key_a = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-a",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-a",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-a",
        )
        key_b = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-b",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-b",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-b",
        )

        world_state.add_resource(key_a)
        world_state.add_resource(key_b)

        selected = select_resources(world_state, "key_id=key-a", 10)
        assert len(selected) == 1
        assert selected[0].id == key_a.id

    def test_select_by_alias(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by alias, including the 'none' sentinel."""
        aliased_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-aliased",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-aliased",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-aliased",
            alias="alias/my-key",
        )
        unaliased_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-unaliased",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-unaliased",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-unaliased",
        )

        world_state.add_resource(aliased_key)
        world_state.add_resource(unaliased_key)

        selected = select_resources(world_state, "alias=alias/my-key", 10)
        assert len(selected) == 1
        assert selected[0].id == aliased_key.id

        selected = select_resources(world_state, "alias=none", 10)
        assert len(selected) == 1
        assert selected[0].id == unaliased_key.id

    def test_select_by_key_spec(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by key_spec."""
        symmetric_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-sym",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-sym",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-sym",
            key_spec="SYMMETRIC_DEFAULT",
        )
        rsa_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-rsa",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-rsa",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-rsa",
            key_spec="RSA_2048",
        )

        world_state.add_resource(symmetric_key)
        world_state.add_resource(rsa_key)

        selected = select_resources(world_state, "key_spec=RSA_2048", 10)
        assert len(selected) == 1
        assert selected[0].id == rsa_key.id

    def test_select_by_key_usage(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by key_usage."""
        encrypt_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-encrypt",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-encrypt",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-encrypt",
            key_usage="ENCRYPT_DECRYPT",
        )
        sign_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-sign",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-sign",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-sign",
            key_usage="SIGN_VERIFY",
        )

        world_state.add_resource(encrypt_key)
        world_state.add_resource(sign_key)

        selected = select_resources(world_state, "key_usage=SIGN_VERIFY", 10)
        assert len(selected) == 1
        assert selected[0].id == sign_key.id

    def test_select_by_kms_state(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by kms_state."""
        enabled_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-enabled",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-enabled",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-enabled",
            kms_state=KMSKeyState.ENABLED,
        )
        disabled_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-disabled",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-disabled",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-disabled",
            kms_state=KMSKeyState.DISABLED,
        )

        world_state.add_resource(enabled_key)
        world_state.add_resource(disabled_key)

        selected = select_resources(world_state, "kms_state=Disabled", 10)
        assert len(selected) == 1
        assert selected[0].id == disabled_key.id

    def test_key_spec_selector_non_kms_returns_false(self, world_state: WorldState) -> None:
        """Test that key_spec selector does not match non-KMS resources."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "key_spec=SYMMETRIC_DEFAULT", 10)
        assert len(selected) == 0


# ==============================================================================
# API Gateway Selector Tests
# ==============================================================================


class TestAPIGatewaySelectors:
    """Tests for API Gateway-specific selectors."""

    def test_select_by_api_id(self, world_state: WorldState) -> None:
        """Test selecting API Gateway APIs by api_id."""
        rest_api = APIGatewayResource(
            id="apigw-rest",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="abc123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123",
            api_name="my-rest-api",
        )
        http_api = APIGatewayResource(
            id="apigw-http",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="def456",
            api_arn="arn:aws:apigateway:us-east-1::/apis/def456",
            api_name="my-http-api",
        )

        world_state.add_resource(rest_api)
        world_state.add_resource(http_api)

        selected = select_resources(world_state, "api_id=abc123", 10)
        assert len(selected) == 1
        assert selected[0].id == "apigw-rest"

    def test_select_by_api_name(self, world_state: WorldState) -> None:
        """Test selecting API Gateway APIs by api_name."""
        rest_api = APIGatewayResource(
            id="apigw-rest",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="abc123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123",
            api_name="my-rest-api",
        )
        http_api = APIGatewayResource(
            id="apigw-http",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="def456",
            api_arn="arn:aws:apigateway:us-east-1::/apis/def456",
            api_name="my-http-api",
        )

        world_state.add_resource(rest_api)
        world_state.add_resource(http_api)

        selected = select_resources(world_state, "api_name=my-http-api", 10)
        assert len(selected) == 1
        assert selected[0].id == "apigw-http"

    def test_select_by_api_type(self, world_state: WorldState) -> None:
        """Test selecting API Gateway APIs by api_type."""
        rest_api = APIGatewayResource(
            id="apigw-rest",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="abc123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123",
            api_name="my-rest-api",
            api_type="REST",
        )
        websocket_api = APIGatewayResource(
            id="apigw-ws",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="ghi789",
            api_arn="arn:aws:apigateway:us-east-1::/apis/ghi789",
            api_name="my-websocket-api",
            api_type="WEBSOCKET",
        )

        world_state.add_resource(rest_api)
        world_state.add_resource(websocket_api)

        selected = select_resources(world_state, "api_type=WEBSOCKET", 10)
        assert len(selected) == 1
        assert selected[0].id == "apigw-ws"

    def test_select_by_endpoint_type(self, world_state: WorldState) -> None:
        """Test selecting API Gateway APIs by endpoint_type."""
        regional_api = APIGatewayResource(
            id="apigw-regional",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="abc123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123",
            api_name="regional-api",
            endpoint_type="REGIONAL",
        )
        edge_api = APIGatewayResource(
            id="apigw-edge",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="def456",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/def456",
            api_name="edge-api",
            endpoint_type="EDGE",
        )

        world_state.add_resource(regional_api)
        world_state.add_resource(edge_api)

        selected = select_resources(world_state, "endpoint_type=EDGE", 10)
        assert len(selected) == 1
        assert selected[0].id == "apigw-edge"

    def test_select_by_api_state(self, world_state: WorldState) -> None:
        """Test selecting API Gateway APIs by api_state."""
        active_api = APIGatewayResource(
            id="apigw-active",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="abc123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123",
            api_name="active-api",
            api_state=APIGatewayState.ACTIVE,
        )
        updating_api = APIGatewayResource(
            id="apigw-updating",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="def456",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/def456",
            api_name="updating-api",
            api_state=APIGatewayState.UPDATING,
        )

        world_state.add_resource(active_api)
        world_state.add_resource(updating_api)

        selected = select_resources(world_state, "api_state=UPDATING", 10)
        assert len(selected) == 1
        assert selected[0].id == "apigw-updating"

    def test_endpoint_type_selector_non_apigateway_returns_false(
        self, world_state: WorldState
    ) -> None:
        """Test that endpoint_type selector does not match non-API-Gateway resources."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "endpoint_type=REGIONAL", 10)
        assert len(selected) == 0


# ==============================================================================
# Shared monthly_requests Selector Tests (KMS / API Gateway)
# ==============================================================================


class TestMonthlyRequestsSelector:
    """Tests for the shared monthly_requests selector."""

    def test_select_kms_by_monthly_requests(self, world_state: WorldState) -> None:
        """Test selecting KMS keys by monthly_requests."""
        low_traffic_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-low",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-low",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-low",
            monthly_requests=5000,
        )
        high_traffic_key = KMSKeyResource(
            id="arn:aws:kms:us-east-1:123456789012:key/key-high",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            key_id="key-high",
            key_arn="arn:aws:kms:us-east-1:123456789012:key/key-high",
            monthly_requests=50000,
        )

        world_state.add_resource(low_traffic_key)
        world_state.add_resource(high_traffic_key)

        selected = select_resources(world_state, "monthly_requests=50000", 10)
        assert len(selected) == 1
        assert selected[0].id == high_traffic_key.id

    def test_select_apigateway_by_monthly_requests(self, world_state: WorldState) -> None:
        """Test selecting API Gateway APIs by monthly_requests."""
        low_traffic_api = APIGatewayResource(
            id="apigw-low",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="abc123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123",
            api_name="low-traffic-api",
            monthly_requests=1000,
        )
        high_traffic_api = APIGatewayResource(
            id="apigw-high",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            api_id="def456",
            api_arn="arn:aws:apigateway:us-east-1::/apis/def456",
            api_name="high-traffic-api",
            monthly_requests=2000000,
        )

        world_state.add_resource(low_traffic_api)
        world_state.add_resource(high_traffic_api)

        selected = select_resources(world_state, "monthly_requests=2000000", 10)
        assert len(selected) == 1
        assert selected[0].id == high_traffic_api.id

    def test_monthly_requests_selector_non_matching_type_returns_false(
        self, world_state: WorldState
    ) -> None:
        """Test that monthly_requests selector does not match unrelated resources."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "monthly_requests=10000", 10)
        assert len(selected) == 0


# ==============================================================================
# Unknown Selector Key Tests
# ==============================================================================


class TestUnknownSelectorKey:
    """Tests for unknown selector keys.

    Unknown selector keys used to silently select nothing (a resource
    filter that always evaluates to False, with no signal to the scenario
    author). They now raise ValueError, both from `select_resources` and
    from `_matches_selector` directly.
    """

    def test_unknown_selector_key_raises(self, world_state: WorldState) -> None:
        """Test that an unknown selector key raises ValueError."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        with pytest.raises(ValueError, match="Unknown selector key"):
            select_resources(world_state, "nonexistent_key=value", 10)

    def test_unknown_selector_key_raises_even_with_no_resources(
        self, world_state: WorldState
    ) -> None:
        """Unknown key must raise even when there are no resources to filter."""
        with pytest.raises(ValueError, match="Unknown selector key"):
            select_resources(world_state, "nonexistent_key=value", 10)

    def test_unknown_selector_key_did_you_mean(self, world_state: WorldState) -> None:
        """A typo'd but close key gets a did-you-mean suggestion."""
        with pytest.raises(ValueError, match="Did you mean 'instance_type'"):
            select_resources(world_state, "instance_typ=t3.micro", 10)

    def test_tag_key_is_never_unknown(self, world_state: WorldState) -> None:
        """Tag keys/values are arbitrary user data, not part of the selector
        vocabulary -- any tag:<key> must be accepted, never treated as an
        unknown selector key."""
        ec2_instance = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Team": "data"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world_state.add_resource(ec2_instance)

        selected = select_resources(world_state, "tag:anything_goes_here=x", 10)
        assert len(selected) == 0

        selected = select_resources(world_state, "tag:Team=data", 10)
        assert len(selected) == 1
        assert selected[0].id == "i-001"

    def test_matches_selector_raises_for_unknown_key(self) -> None:
        """_matches_selector itself raises for unknown keys (direct callers)."""
        ec2 = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="m5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        with pytest.raises(ValueError, match="Unknown selector key"):
            _matches_selector(ec2, "nonexistent_key", "value")


# ==============================================================================
# _matches_selector Direct Tests
# ==============================================================================


class TestMatchesSelectorDirect:
    """Direct tests for _matches_selector function."""

    def test_matches_selector_instance_type_match(self) -> None:
        """Test _matches_selector for matching instance_type."""
        ec2 = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="m5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        assert _matches_selector(ec2, "instance_type", "m5.large") is True
        assert _matches_selector(ec2, "instance_type", "t3.micro") is False

    def test_matches_selector_state_match(self) -> None:
        """Test _matches_selector for matching state."""
        ec2 = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="m5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        assert _matches_selector(ec2, "state", "running") is True
        assert _matches_selector(ec2, "state", "stopped") is False

    def test_matches_selector_tag_match(self) -> None:
        """Test _matches_selector for matching tags."""
        ec2 = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Environment": "prod"},
            instance_type="m5.large",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        assert _matches_selector(ec2, "tag:Environment", "prod") is True
        assert _matches_selector(ec2, "tag:Environment", "dev") is False
        assert _matches_selector(ec2, "tag:NonExistent", "value") is False


# ==============================================================================
# VALID_SELECTOR_KEYS Drift Guard
# ==============================================================================


class TestValidSelectorKeysDriftGuard:
    """`VALID_SELECTOR_KEYS` is a hand-maintained mirror of the non-tag
    `selector_key ==` branches in `_matches_selector`. `scenario.py` treats
    it as the single source of truth for load-time validation, so it must
    never drift from the actual if-chain: a forgotten entry here would make
    scenario loading reject a selector key that `_matches_selector` really
    does handle.
    """

    def test_valid_selector_keys_matches_matches_selector_branches(self) -> None:
        import inspect
        import re

        source = inspect.getsource(_matches_selector)
        branch_keys = set(re.findall(r'selector_key\s*==\s*"(\w+)"', source))
        assert branch_keys == VALID_SELECTOR_KEYS, (
            "VALID_SELECTOR_KEYS has drifted from _matches_selector's branches. "
            f"In branches but not VALID_SELECTOR_KEYS: {branch_keys - VALID_SELECTOR_KEYS}. "
            f"In VALID_SELECTOR_KEYS but not branches: {VALID_SELECTOR_KEYS - branch_keys}."
        )
