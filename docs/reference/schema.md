<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Schema Reference

Generated from `schemas/cur2_columns.json` and `schemas/focus_v1_*_columns.json`, which are the pinned source of truth: `curgen.schemas` builds its pyarrow schemas from these files rather than hand-deriving them in code.

Every pinned column is written to the Parquet output, in this order. Columns CURGen does not populate today are still present and correctly typed — a CUR 2.0 consumer expects the full data dictionary, not a subset. `in_scope: false` means **not populated today**, not unsupported: the column ships in the schema and a later change may start filling it. CUR 2.0 columns are alphabetical by name; its timestamps are UTC wall-clock values in timezone-naive Parquet timestamps, non-nullable numbers are `0.0` where they do not apply, non-nullable strings are never null, blank nullable strings are null and map columns are never null (an empty map when empty).

FOCUS columns also carry the specification's requirement level — `Mandatory`, `Conditional`, `Recommended` or `Optional` — as `level` metadata in each `schemas/focus_v1_*_columns.json` file. It is spec metadata only: it does not change the Parquet schema, which is identical whether or not a record declares a level. CUR 2.0 has no equivalent notion, so its table has no Level column. FOCUS v1.2 is pinned from AWS's own export table, `FOCUS_1_2_AWS`; its three `x_` columns are AWS's and have no level.

## CUR 2.0 — 131 columns

126 in scope, 5 present but not populated. File: `schemas/cur2_columns.json`.

| Group | In scope / total | Columns |
|---|---|---|
| `bill` | 8 / 8 | `bill_bill_type`, `bill_billing_entity`, `bill_billing_period_end_date`, `bill_billing_period_start_date`, `bill_invoice_id`, `bill_invoicing_entity`, `bill_payer_account_id`, `bill_payer_account_name` |
| `capacity_reservation` | 3 / 3 | `capacity_reservation_capacity_reservation_arn`, `capacity_reservation_capacity_reservation_status`, `capacity_reservation_capacity_reservation_type` |
| `cost_category` | 1 / 1 | `cost_category` |
| `discount` | 2 / 3 | `discount`, `discount_bundled_discount`, `discount_total_discount` |
| `identity` | 2 / 2 | `identity_line_item_id`, `identity_time_interval` |
| `line_item` | 24 / 25 | `line_item_availability_zone`, `line_item_blended_cost`, `line_item_blended_rate`, `line_item_currency_code`, `line_item_iam_principal`, `line_item_legal_entity`, `line_item_line_item_description`, `line_item_line_item_type`, `line_item_net_unblended_cost`, `line_item_net_unblended_rate`, `line_item_normalization_factor`, `line_item_normalized_usage_amount`, `line_item_operation`, `line_item_product_code`, `line_item_resource_id`, `line_item_tax_type`, `line_item_unblended_cost`, `line_item_unblended_rate`, `line_item_usage_account_id`, `line_item_usage_account_name`, `line_item_usage_amount`, `line_item_usage_end_date`, `line_item_usage_start_date`, `line_item_usage_type`, `line_item_user_identifier` |
| `pricing` | 10 / 10 | `pricing_currency`, `pricing_lease_contract_length`, `pricing_offering_class`, `pricing_public_on_demand_cost`, `pricing_public_on_demand_rate`, `pricing_purchase_option`, `pricing_rate_code`, `pricing_rate_id`, `pricing_term`, `pricing_unit` |
| `product` | 19 / 22 | `product`, `product_comment`, `product_fee_code`, `product_fee_description`, `product_from_location`, `product_from_location_type`, `product_from_region_code`, `product_instance_family`, `product_instance_type`, `product_instancesku`, `product_location`, `product_location_type`, `product_operation`, `product_pricing_unit`, `product_product_family`, `product_region_code`, `product_servicecode`, `product_sku`, `product_to_location`, `product_to_location_type`, `product_to_region_code`, `product_usagetype` |
| `reservation` | 27 / 27 | `reservation_amortized_upfront_cost_for_usage`, `reservation_amortized_upfront_fee_for_billing_period`, `reservation_availability_zone`, `reservation_effective_cost`, `reservation_end_time`, `reservation_modification_status`, `reservation_net_amortized_upfront_cost_for_usage`, `reservation_net_amortized_upfront_fee_for_billing_period`, `reservation_net_effective_cost`, `reservation_net_recurring_fee_for_usage`, `reservation_net_unused_amortized_upfront_fee_for_billing_period`, `reservation_net_unused_recurring_fee`, `reservation_net_upfront_value`, `reservation_normalized_units_per_reservation`, `reservation_number_of_reservations`, `reservation_recurring_fee_for_usage`, `reservation_reservation_a_r_n`, `reservation_start_time`, `reservation_subscription_id`, `reservation_total_reserved_normalized_units`, `reservation_total_reserved_units`, `reservation_units_per_reservation`, `reservation_unused_amortized_upfront_fee_for_billing_period`, `reservation_unused_normalized_unit_quantity`, `reservation_unused_quantity`, `reservation_unused_recurring_fee`, `reservation_upfront_value` |
| `resource_tags` | 1 / 1 | `resource_tags` |
| `savings_plan` | 17 / 17 | `savings_plan_amortized_upfront_commitment_for_billing_period`, `savings_plan_end_time`, `savings_plan_instance_type_family`, `savings_plan_net_amortized_upfront_commitment_for_billing_period`, `savings_plan_net_recurring_commitment_for_billing_period`, `savings_plan_net_savings_plan_effective_cost`, `savings_plan_offering_type`, `savings_plan_payment_option`, `savings_plan_purchase_term`, `savings_plan_recurring_commitment_for_billing_period`, `savings_plan_region`, `savings_plan_savings_plan_a_r_n`, `savings_plan_savings_plan_effective_cost`, `savings_plan_savings_plan_rate`, `savings_plan_start_time`, `savings_plan_total_commitment_to_date`, `savings_plan_used_commitment` |
| `split_line_item` | 11 / 11 | `split_line_item_actual_usage`, `split_line_item_net_split_cost`, `split_line_item_net_unused_cost`, `split_line_item_parent_resource_id`, `split_line_item_public_on_demand_split_cost`, `split_line_item_public_on_demand_unused_cost`, `split_line_item_reserved_usage`, `split_line_item_split_cost`, `split_line_item_split_usage`, `split_line_item_split_usage_ratio`, `split_line_item_unused_cost` |
| `tags` | 1 / 1 | `tags` |

<details>
<summary>All columns, with type, nullability, scope and description</summary>

| Column | Type | Nullable | In scope | Description |
|---|---|---|---|---|
| `bill_bill_type` | `string` | no | yes | The type of bill that this report covers. There are three bill types:+ **Anniversary:** Line items for services that you used during the month. + **Purchase:** Line items for upfront service fees. + **Refund:** Line items for refunds. |
| `bill_billing_entity` | `string` | no | yes | Helps you identify whether your invoices or transactions are for AWS Marketplace or for purchases of other AWS services. |
| `bill_billing_period_end_date` | `timestamp` | no | yes | The end date of the billing period that is covered by this report, in UTC. The format is `YYYY-MM-DDTHH:mm:ssZ`. |
| `bill_billing_period_start_date` | `timestamp` | no | yes | The start date of the billing period that is covered by this report, in UTC. The format is `YYYY-MM-DDTHH:mm:ssZ`. |
| `bill_invoice_id` | `string` | yes | yes | The ID associated with a specific line item. Until the report is final, the `InvoiceId` is blank. |
| `bill_invoicing_entity` | `string` | no | yes | The AWS entity that issues the invoice. |
| `bill_payer_account_id` | `string` | yes | yes | The account ID of the paying account. For an organization in AWS Organizations, this is the account ID of the management account. |
| `bill_payer_account_name` | `string` | yes | yes | The account name of the paying account. For an organization in AWS Organizations, this is the name of the management account. |
| `capacity_reservation_capacity_reservation_arn` | `string` | yes | yes | **Table configuration:** Added by: INCLUDE CAPACITY RESERVATION DATA The capacity reservation ARN represents the unique identifier of the capacity reservation |
| `capacity_reservation_capacity_reservation_status` | `string` | yes | yes | **Table configuration:** Added by: INCLUDE CAPACITY RESERVATION DATA Indicates whether the line item represents either the consumption or the cancellation (in the case of Future-dated Capacity reservation) of the capacity reservation identified in the capacity\_reservation\_capacity\_reservation\_arn column or when the capacity reservation is unused or when the capacity reservation is reserved. |
| `capacity_reservation_capacity_reservation_type` | `string` | yes | yes | **Table configuration:** Added by: INCLUDE CAPACITY RESERVATION DATA The capacity reservation type field represents the type of capacity reservation purchased. Currently, there are 2 types ODCR and EC2 Capacity Blocks for ML |
| `cost_category` | `mapmap<string, string>` | yes | yes | A map column containing key-value pairs of the cost categories and their values for a given line item. These keys and values are populated based on the categorization rules you create in the cost categories feature. A cost category key only appears in the map column if it has a value that applies to the specific line item. The keys of this column can be queried as individual columns using the dot operator. For more information, see Data query. |
| `discount` | `mapmap<string, double>` | yes | yes | **Table configuration:** Removed by: INCLUDE MANUAL DISCOUNT COMPATIBILITY A "struct" column containing key-value pairs of any specific discounts that apply to this line item. The keys correspond to a discount type and the values correspond to either the discount value or other information. The values in this column are either data type "numeric" or "string" depending on the specific key. The keys of this column can be queried as individual columns by using the dot operator. For more information, see Data query. This column is not available when "Manual discount compatibility" is enabled. When it's enabled, discounts are populated as separate line items and not in this column. |
| `discount_bundled_discount` | `double` | yes | no | The bundled discount applied to the line item. A bundled discount is a usage-based discount that provides free or discounted usage of a service or feature based on the usage of another service or feature. As of August 2025, bundled discounts are applied using an "Owner-first approach" where discounts are first applied to the account that generates the source usage. Within the source account, discounts are applied based on the following sequence:+ Highest per-unit price + Earlier usage timestamps + Larger usage amounts when other factors are equal Any remaining discounts are distributed across other accounts in the Consolidated Billing Family (CBF) based on the following sequence:+ Highest per-unit price + Ascending order of account Id + Earlier usage timestamps + Larger usage amounts Examples of bundled discounts include:+ If you use AWS Shield Advanced, then you don't have to pay for AWS WAF separately. AWS WAF usage is bundled with AWS Shield Advanced. For more information about AWS Shield Advanced, see Amazon CloudFront pricing. + If you create a NAT gateway with AWS Network Firewall, then the standard NAT gateway processing and per-hour usage charges are waived on a one-to-one basis with the firewall's processing per GB and usage hours. For more information, see AWS Network Firewall pricing. + With Amazon Interactive Video Service (IVS) Chat, for every hour of video input sent, you get 2,700 sent messages and 270,000 delivered messages at no additional cost. For more information, see Amazon Interactive Video Service pricing. |
| `discount_total_discount` | `double` | yes | yes | **Table configuration:** Removed by: `INCLUDE MANUAL DISCOUNT COMPATIBILITY` The sum of all the discount columns for the corresponding line item. This column is not available when "Manual discount compatibility" is enabled. When it's enabled, discounts are populated as separate line items and not in this column. |
| `identity_line_item_id` | `string` | yes | yes | This field is generated for each line item and is unique in a given partition. This does not guarantee that the field will be unique across an entire delivery (that is, all partitions in an update) of the AWS CUR. The line item ID isn't consistent between different Cost and Usage Reports and can't be used to identify the same line item across different reports. |
| `identity_time_interval` | `string` | no | yes | The time interval that this line item applies to, in the following format: `YYYY-MM-DDTHH:mm:ssZ/YYYY-MM-DDTHH:mm:ssZ`. The time interval is in UTC and can either be daily or hourly, depending on the report granularity. |
| `line_item_availability_zone` | `string` | yes | yes | The Availability Zone that hosts this line item. For example, us-east-1a or us-east-1b. |
| `line_item_blended_cost` | `double` | no | yes | The `BlendedRate` multiplied by the `UsageAmount`. **BlendedCost** is blank for line items that have a **LineItemType** of **Discount**. Discounts are calculated using only the unblended cost of a member account, aggregated by member account and SKU. As a result, **BlendedCost** is not available for discounts. |
| `line_item_blended_rate` | `string` | yes | yes | The `BlendedRate` is the average cost incurred for each SKU across an organization. For example, the Amazon S3 blended rates are the total cost of storage divided by the amount of data stored per month. For accounts with RIs, the blended rates are calculated as the average costs of the RIs and the On-Demand Instances. Blended rates are calculated at the management account level, and used to allocate costs to each member account. For more information, see Blended Rates and Costs in the *AWS Billing User Guide*. |
| `line_item_currency_code` | `string` | no | yes | The currency that this line item is shown in. All AWS customers are billed in US dollars by default. To change your billing currency, see Changing which currency you use to pay your bill in the *AWS Billing User Guide*. |
| `line_item_iam_principal` | `string` | yes | yes | The IAM ARN of the principal that performed the Amazon Bedrock model inference. This column is populated when you enable IAM principal data in your CUR 2.0 data export. Currently supported for Amazon Bedrock only. |
| `line_item_legal_entity` | `string` | yes | yes | The Seller of Record of a specific product or service. In most cases, the invoicing entity and legal entity are the same. The values might differ for third-party AWS Marketplace transactions. Possible values include:+ **Amazon Web Services, Inc.**: The entity that sells AWS services. + **Amazon Web Services India Private Limited**: The local Indian entity that acts as a reseller for AWS services in India. |
| `line_item_line_item_description` | `string` | yes | yes | The description of the line item type. For example, the description of a usage line item summarizes the type of usage incurred during a specific time period. For size-flexible RIs, the description corresponds to the RI the benefit was applied to. For example, if a line item corresponds to a `t2.micro` and a `t2.small` RI was applied to the usage, the **line\_item\_line\_item\_description** displays `t2.small`. The description for a usage line item with an RI discount contains the pricing plan covered by the line item. |
| `line_item_line_item_type` | `string` | no | yes | The type of charge covered by this line item. The possible types are as follows:+ **BundledDiscount**: A usage-based discount that provides free or discounted usage of a service or feature based on the usage of another service or feature. + **Credit**: Any credits that AWS applied to your bill. See the **Description** column for details. AWS might update reports after they've been finalized, if AWS applies a credit to your account for the month after finalizing your bill. + **Discount**: Any discounts that AWS applied to your usage. This specific line item name may vary and require parsing based on the discount. For more information, refer to the **lineItem/LineItemDescription** column. + **DiscountedUsage**: The rate of any instances for which you had Reserved Instance (RI) benefits. + **Fee**: Any upfront annual fee that you paid for subscriptions. For example, the upfront fee that you paid for an **All Upfront RI** or a **Partial Upfront RI**. + **Refund**: The negative charges that AWS refunded money for. Review the **Description** column for details. AWS might update reports after they've been finalized, if AWS applies a refund to your account for the month after finalizing your bill. + **RIFee**: The monthly recurring fee for subscriptions. For example, the recurring fee for **Partial Upfront RIs**, **No Upfront RIs**, and **All Upfronts** that you pay every month. Although the RIFee might be $0 for all upfront reservations, this line is still populated for those reservation types to provide other columns such as **reservation/AmortizedUpfrontFeeForBillingPeriod** and **reservation/ReservationARN**. + **Tax**: Any taxes that AWS applied to your bill. For example, VAT or US sales tax. + **Usage**: Any usage that is charged at On-Demand Instance rates. + **SavingsPlanUpfrontFee**: Any one-time upfront fee from your purchase of an All Upfront or Partial Upfront Savings Plan. + **SavingsPlanRecurringFee**: Any recurring hourly charges that correspond with your No Upfront or Partial Upfront Savings Plan. The Savings Plan recurring fee is initially added to your bill on the day that you purchase a No Upfront or Partial Upfront Savings Plan. After the initial purchase, AWS adds the recurring fee to the first day of each billing period thereafter. + **SavingsPlanCoveredUsage**: Any On-Demand cost that is covered by your Savings Plan. Savings Plan covered usage line items are offset by the corresponding Savings Plan negation items. + **SavingsPlanNegation** – Any offset cost through your Savings Plan benefit that’s associated with the corresponding Savings Plan covered usage item. + **FlateRateSubscription** - Any hourly subscription fee AWS applied to your bill for services with subscription fee. For example, Kiro Enterprise. |
| `line_item_net_unblended_cost` | `double` | yes | yes | The actual after-discount cost that you're paying for the line item. This column is only included in your report when your account has a discount in the applicable billing period. |
| `line_item_net_unblended_rate` | `string` | yes | yes | The actual after-discount rate that you're paying for the line item. This column is only included in your report when your account has a discount in the applicable billing period. |
| `line_item_normalization_factor` | `double` | no | yes | As long as the instance has shared tenancy, AWS can apply all Regional Linux or Unix Amazon EC2 and Amazon RDS RI discounts to all instance sizes in an instance family and AWS Region. This also applies to RI discounts for member accounts in an organization. All new and existing Amazon EC2 and Amazon RDS size-flexible RIs are sized according to a normalization factor, based on the instance size. |
| `line_item_normalized_usage_amount` | `double` | no | yes | The amount of usage that you incurred, in normalized units, for size-flexible RIs. The **NormalizedUsageAmount** is equal to **UsageAmount** multiplied by **NormalizationFactor**. |
| `line_item_operation` | `string` | yes | yes | The specific AWS operation covered by this line item. This describes the specific usage of the line item. For example, a value of RunInstances indicates the operation of an Amazon EC2 instance. |
| `line_item_product_code` | `string` | yes | yes | The code of the product measured. For example, Amazon EC2 is the product code for Amazon Elastic Compute Cloud. |
| `line_item_resource_id` | `string` | yes | yes | **Table configuration:** Added by: INCLUDE RESOURCES (Optional) If you chose to include individual resource IDs in your report, this column contains the ID of the resource that you provisioned. For example, an Amazon S3 storage bucket, an Amazon EC2 compute instance, or an Amazon RDS database can each have a resource ID. This field is blank for usage types that aren't associated with an instantiated host, such as data transfers and API requests, and line item types such as discounts, credits, and taxes. |
| `line_item_tax_type` | `string` | yes | yes | The type of tax that AWS applied to this line item. |
| `line_item_unblended_cost` | `double` | no | yes | The UnblendedCost is the UnblendedRate multiplied by the UsageAmount. |
| `line_item_unblended_rate` | `string` | yes | yes | In consolidated billing for accounts using AWS Organizations, the unblended rate is the rate associated with an individual account's service usage. For Amazon EC2 and Amazon RDS line items that have an RI discount applied to them, the `UnblendedRate` is `0`. Line items with an RI discount have a `LineItemType` of `DiscountedUsage`. |
| `line_item_usage_account_id` | `string` | yes | yes | The account ID of the account that used this line item. For organizations, this can be either the management account or a member account. You can use this field to track costs or usage by account. |
| `line_item_usage_account_name` | `string` | yes | yes | The name of the account that used this line item. For organizations, this can be either the management account or a member account. You can use this field to track costs or usage by account. |
| `line_item_usage_amount` | `double` | no | yes | The amount of usage that you incurred during the specified time period. For size-flexible Reserved Instances, use the **reservation/TotalReservedUnits** column instead. Certain subscription charges will have a **UsageAmount** of `0`. |
| `line_item_usage_end_date` | `timestamp` | no | yes | The end date and time for the corresponding line item in UTC, exclusive. The format is YYYY-MM-DDTHH:mm:ssZ. |
| `line_item_usage_start_date` | `timestamp` | no | yes | The start date and time for the line item in UTC, inclusive. The format is YYYY-MM-DDTHH:mm:ssZ. |
| `line_item_usage_type` | `string` | yes | yes | The usage details of the line item. For example, USW2-BoxUsage:m2.2xlarge describes an M2 High Memory Double Extra Large instance in the US West (Oregon) Region. |
| `line_item_user_identifier` | `string` | yes | no | The Identity Access Management (IAM) Identity Center identifier of a workforce user. The monthly flat-rate subscription and on-demand charges are calculated for the user identified by this identifier. |
| `pricing_currency` | `string` | yes | yes | The currency that the pricing data is shown in. |
| `pricing_lease_contract_length` | `string` | yes | yes | The length of time that your RI is reserved for. |
| `pricing_offering_class` | `string` | yes | yes | The offering class of the Reserved Instance. |
| `pricing_public_on_demand_cost` | `double` | no | yes | The total cost for the line item based on public On-Demand Instance rates. If you have SKUs with multiple On-Demand public costs, the equivalent cost for the highest tier is displayed. For example, services offering free-tiers or tiered pricing. |
| `pricing_public_on_demand_rate` | `string` | yes | yes | The public On-Demand Instance rate in this billing period for the specific line item of usage. If you have SKUs with multiple On-Demand public rates, the equivalent rate for the highest tier is displayed. For example, services offering free-tiers or tiered pricing. |
| `pricing_purchase_option` | `string` | yes | yes | How you chose to pay for this line item. Valid values are All Upfront, Partial Upfront, and No Upfront. |
| `pricing_rate_code` | `string` | yes | yes | A unique code for a product/offer/pricing-tier combination. The product and term combinations can have multiple price dimensions, such as a free tier, low-use tier, and high-use tier. |
| `pricing_rate_id` | `string` | yes | yes | The ID of the rate for a line item. |
| `pricing_term` | `string` | yes | yes | Whether your AWS usage is Reserved or On-Demand. |
| `pricing_unit` | `string` | yes | yes | The pricing unit AWS used to calculate your usage cost. For example, the pricing unit for Amazon EC2 instance usage is in hours. |
| `product` | `mapmap<string, string>` | yes | yes | A map column containing key-value pairs of multiple product attributes and their values for a given line item. A product attribute only appears in the map column if it has a value that applies to the specific line item. Any product column that appeared in legacy CUR, but is not part of the CUR 2.0 static schema, appears in this map column. The keys of this column can be queried as individual columns by using the dot operator. For more information, see Data query. For some AWS services, the map includes additional service-specific attributes. For the list of these attributes and the services that populate them, see Service-specific product attributes. |
| `product_comment` | `string` | yes | no | A comment regarding the product. |
| `product_fee_code` | `string` | yes | yes | The code that refers to the fee. |
| `product_fee_description` | `string` | yes | yes | The description for the product fee. |
| `product_from_location` | `string` | yes | yes | Describes the location where the usage originated from. |
| `product_from_location_type` | `string` | yes | yes | Describes the location type where the usage originated from. |
| `product_from_region_code` | `string` | yes | yes | Describes the source Region code for the AWS service. |
| `product_instance_family` | `string` | yes | yes | Describes your Amazon EC2 instance family. Amazon EC2 provides you with a large number of options across 10 different instance types, each with one or more size options, organized into distinct instance families optimized for different types of applications. |
| `product_instance_type` | `string` | yes | yes | Describes the instance type, size, and family, which define the CPU, networking, and storage capacity of your instance. |
| `product_instancesku` | `string` | yes | no | The SKU of the product instance |
| `product_location` | `string` | yes | yes | Describes the Region that your Amazon S3 bucket resides in. |
| `product_location_type` | `string` | yes | yes | Describes the endpoint of your task. |
| `product_operation` | `string` | yes | yes | Describes the specific AWS operation that this line item covers. |
| `product_pricing_unit` | `string` | yes | no | The smallest billing unit for an AWS service. For example, 0.01c per API call. |
| `product_product_family` | `string` | yes | yes | The category for the type of product. For Amazon Bedrock line items, this is populated with the unified value Amazon Bedrock, so that all Amazon Bedrock usage can be identified under a single product family. |
| `product_region_code` | `string` | yes | yes | A Region is a physical location around the world where data centers are clustered. AWS calls each group of logical data centers an Availability Zone (AZ). Each AWS Region consists of multiple, isolated, and physically separate AZs within a geographical area. The Region code attribute has the same name as an AWS Region, and specifies where the AWS service is available. |
| `product_servicecode` | `string` | yes | yes | This identifies the specific AWS service to the customer as a unique short abbreviation. |
| `product_sku` | `string` | yes | yes | A unique code for a product. The SKU is created by combining the `ProductCode`, `UsageType`, and `Operation`. For size-flexible RIs, the SKU uses the instance that was used. For example, if you used a `t2.micro` instance and AWS applied a `t2.small` RI discount to the usage, the line item SKU is created with the `t2.micro`. |
| `product_to_location` | `string` | yes | yes | Describes the location usage destination. |
| `product_to_location_type` | `string` | yes | yes | Describes the destination location of the service usage. |
| `product_to_region_code` | `string` | yes | yes | Describes the source Region code for the AWS service. |
| `product_usagetype` | `string` | yes | yes | Describes the usage details of the line item. |
| `reservation_amortized_upfront_cost_for_usage` | `double` | no | yes | The initial upfront payment for all upfront RIs and partial upfront RIs amortized for usage time. The value is equal to: RIAmortizedUpfrontFeeForBillingPeriod \* The normalized usage amount for DiscountedUsage line items / The normalized usage amount for the RIFee. Because there are no upfront payments for no upfront RIs, the value for a no upfront RI is 0. We don't provide this value for Dedicated Host reservations at this time. The change will be made in a future update. |
| `reservation_amortized_upfront_fee_for_billing_period` | `double` | no | yes | Describes how much of the upfront fee for this reservation is costing you for the billing period. The initial upfront payment for all upfront RIs and partial upfront RIs, amortized over this month. Because there are no upfront fees for no upfront RIs, the value for no upfront RIs is `0`. We don't provide this value for Dedicated Host reservations at this time. The change will be made in a future update. |
| `reservation_availability_zone` | `string` | yes | yes | The Availability Zone of the resource that is associated with this line item. |
| `reservation_effective_cost` | `double` | no | yes | The sum of both the upfront and hourly rate of your RI, averaged into an effective hourly rate. EffectiveCost is calculated by taking the amortizedUpfrontCostForUsage and adding it to the recurringFeeForUsage. |
| `reservation_end_time` | `string` | yes | yes | The end date of the associated RI lease term. |
| `reservation_modification_status` | `string` | yes | yes | Shows whether the RI lease was modified or if it is unaltered. **Original:** The purchased RI was never modified. **System:** The purchased RI was modified using the console or API. **Manual:** The purchased RI was modified using AWS Support assistance. **ManualWithData:** The purchased RI was modified using AWS Support assistance, and AWS calculated estimates for the RI. |
| `reservation_net_amortized_upfront_cost_for_usage` | `double` | yes | yes | The initial upfront payment for All Upfront RIs and Partial Upfront RIs amortized for usage time, if applicable. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_net_amortized_upfront_fee_for_billing_period` | `double` | yes | yes | The cost of the reservation's upfront fee for the billing period. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_net_effective_cost` | `double` | yes | yes | The sum of both the upfront fee and the hourly rate of your RI, averaged into an effective hourly rate. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_net_recurring_fee_for_usage` | `double` | yes | yes | The after-discount cost of the recurring usage fee. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_net_unused_amortized_upfront_fee_for_billing_period` | `double` | yes | yes | The net unused amortized upfront fee for the billing period. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_net_unused_recurring_fee` | `double` | yes | yes | The recurring fees associated with unused reservation hours for Partial Upfront and No Upfront RIs after discounts. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_net_upfront_value` | `double` | yes | yes | The upfront value of the RI with discounts applied. This column is included in your report only when your account has a discount in the applicable billing period. |
| `reservation_normalized_units_per_reservation` | `string` | no | yes | The number of normalized units for each instance of a reservation subscription. |
| `reservation_number_of_reservations` | `string` | no | yes | The number of reservations that are covered by this subscription. For example, one RI subscription might have four associated RI reservations. |
| `reservation_recurring_fee_for_usage` | `double` | no | yes | The recurring fee amortized for usage time, for partial upfront RIs and no upfront RIs. The value is equal to: The unblended cost of the RIFee \* The sum of the normalized usage amount of Usage line items / The normalized usage amount of the RIFee for size flexible Reserved Instances. Because all upfront RIs don't have recurring fee payments greater than 0, the value for all upfront RIs is 0. |
| `reservation_reservation_a_r_n` | `string` | yes | yes | The Amazon Resource Name (ARN) of the RI that this line item benefited from. This is also called the "RI Lease ID". This is a unique identifier of this particular AWS Reserved Instance. The value string also contains the AWS service name and the Region where the RI was purchased. |
| `reservation_start_time` | `string` | yes | yes | The start date of the term of the associated Reserved Instance. |
| `reservation_subscription_id` | `string` | yes | yes | A unique identifier that maps a line item with the associated offer. We recommend you use the RI ARN as your identifier of an AWS Reserved Instance, but both can be used. |
| `reservation_total_reserved_normalized_units` | `string` | no | yes | The total number of reserved normalized units for all instances for a reservation subscription. AWS computes total normalized units by multiplying the reservation/NormalizedUnitsPerReservation with reservation/NumberOfReservations. |
| `reservation_total_reserved_units` | `string` | no | yes | TotalReservedUnits populates for both Fee and RIFee line items with distinct values. |
| `reservation_units_per_reservation` | `string` | no | yes | UnitsPerReservation populates for both Fee and RIFee line items with distinct values. |
| `reservation_unused_amortized_upfront_fee_for_billing_period` | `double` | no | yes | The amortized-upfront-fee-for-billing-period-column amortized portion of the initial upfront fee for all upfront RIs and partial upfront RIs. Because there are no upfront payments for no upfront RIs, the value for no upfront RIs is `0`. We don't provide this value for Dedicated Host reservations at this time. The change will be made in a future update. |
| `reservation_unused_normalized_unit_quantity` | `double` | no | yes | The number of unused normalized units for a size-flexible Regional RI that you didn't use during this billing period. |
| `reservation_unused_quantity` | `double` | no | yes | The number of RI hours that you didn't use during this billing period. |
| `reservation_unused_recurring_fee` | `double` | no | yes | The recurring fees associated with your unused reservation hours for partial upfront and no upfront RIs. Because all upfront RIs don't have recurring fees greater than `0`, the value for All Upfront RIs is `0`. |
| `reservation_upfront_value` | `double` | no | yes | The upfront price paid for your AWS Reserved Instance. For no upfront RIs, this value is `0`. |
| `resource_tags` | `mapmap<string, string>` | yes | yes | A map column containing key-value pairs of resource tags and their values for a given line item. The values in this column are all of data type "string". Resource tag keys only appear in this column if they've been enabled as cost allocation tags in the Billing console. After being enabled, a particular key only appears in the map column if it has a value that applies to the specific line item. The keys of this column can be queried as individual columns using the dot operator. For more information, see Data query. |
| `savings_plan_amortized_upfront_commitment_for_billing_period` | `double` | no | yes | The amount of upfront fee a Savings Plan subscription is costing you for the billing period. The initial upfront payment for **All Upfront Savings Plan** and **Partial Upfront Savings Plan** amortized over the current month. For **No Upfront Savings Plan**, the value is `0`. |
| `savings_plan_end_time` | `string` | yes | yes | The expiration date for the Savings Plan agreement. |
| `savings_plan_instance_type_family` | `string` | yes | yes | The instance family that is associated with the specified usage. |
| `savings_plan_net_amortized_upfront_commitment_for_billing_period` | `double` | yes | yes | The cost of a Savings Plan subscription upfront fee for the billing period. This column is included in your report only when your account has a discount in the applicable billing period. |
| `savings_plan_net_recurring_commitment_for_billing_period` | `double` | yes | yes | The net unblended cost of the Savings Plan fee. This column is included in your report only when your account has a discount in the applicable billing period. |
| `savings_plan_net_savings_plan_effective_cost` | `double` | yes | yes | The effective cost for Savings Plans, which is your usage divided by the fees. This column is included in your report only when your account has a discount in the applicable billing period. |
| `savings_plan_offering_type` | `string` | yes | yes | Describes the type of Savings Plan purchased. |
| `savings_plan_payment_option` | `string` | yes | yes | The payment options available for your Savings Plan. |
| `savings_plan_purchase_term` | `string` | yes | yes | Describes the duration, or term, of the Savings Plan. |
| `savings_plan_recurring_commitment_for_billing_period` | `double` | no | yes | The monthly recurring fee for your Savings Plan subscriptions. For example, the recurring monthly fee for a **Partial Upfront Savings Plan** or **No Upfront Savings Plan**. |
| `savings_plan_region` | `string` | yes | yes | The AWS Region (geographic area) that hosts your AWS services. You can use this field to analyze spend across a particular AWS Region. |
| `savings_plan_savings_plan_a_r_n` | `string` | yes | yes | The unique Savings Plan identifier. |
| `savings_plan_savings_plan_effective_cost` | `double` | no | yes | The proportion of the Savings Plan monthly commitment amount (upfront and recurring) that is allocated to each usage line. |
| `savings_plan_savings_plan_rate` | `double` | no | yes | The Savings Plan rate for the usage. |
| `savings_plan_start_time` | `string` | yes | yes | The start date of the Savings Plan agreement. |
| `savings_plan_total_commitment_to_date` | `double` | no | yes | The total amortized upfront commitment and recurring commitment to date, for that hour. |
| `savings_plan_used_commitment` | `double` | no | yes | The total dollar amount of the Savings Plan commitment used. (SavingsPlanRate multiplied by usage) |
| `split_line_item_actual_usage` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The usage for vCPU, memory, or accelerator resources (based on lineItem/UsageType) you incurred for the specified time period for the Amazon ECS task or Kubernetes pod. |
| `split_line_item_net_split_cost` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The effective cost for Amazon ECS tasks or Kubernetes pods after all discounts have been applied. This column is included in your report only when your account has a discount in the applicable billing period. |
| `split_line_item_net_unused_cost` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The effective unused cost for Amazon ECS tasks or Kubernetes pods after all discounts have been applied. This column is included in your report only when your account has a discount in the applicable billing period. |
| `split_line_item_parent_resource_id` | `string` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The resource ID of the parent EC2 instance associated with the Amazon ECS task or Amazon EKS pod (referenced in the lineItem/ResourceId column). The parent resource ID implies that the ECS task or Kubernetes pod workload for the specified time period ran on the parent EC2 instance. This applies only for Amazon ECS tasks or Kubernetes pods with EC2 launch type. |
| `split_line_item_public_on_demand_split_cost` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The cost for vCPU or memory (based on lineItem/UsageType) allocated for the time period to the Amazon ECS task or Kubernetes pod based on public On-Demand Instance rates (referenced in the pricing/publicOnDemandRate column). |
| `split_line_item_public_on_demand_unused_cost` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The unused cost for vCPU or memory (based on lineItem/UsageType) allocated for the time period to the Amazon ECS task or Kubernetes pod based on public On-Demand Instance rates. Unused costs are costs associated with resources (CPU or memory) on the EC2 instance (referenced in the splitLineItem/ParentResourceIdcolumn) that were not utilized for the specified time period. |
| `split_line_item_reserved_usage` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The usage for vCPU, memory, or accelerator resources (based on lineItem/UsageType) that you configured for the specified time period for the Amazon ECS task or Kubernetes pod. |
| `split_line_item_split_cost` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The cost for vCPU or memory (based on lineItem/UsageType) allocated for the time period to the Amazon ECS task or Kubernetes pod. This includes amortized costs if the EC2 instance (referenced in the splitLineItem/parentResourceId column) has upfront or partial upfront charges for reservations or Savings Plans. |
| `split_line_item_split_usage` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The usage for vCPU or memory (based on lineItem/UsageType) allocated for the specified time period to the Amazon ECS task or Kubernetes pod. This is defined as the maximum usage of splitLineItem/ReservedUsage or splitLineItem/ActualUsage. |
| `split_line_item_split_usage_ratio` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The ratio of vCPU, memory, or accelerator resources (based on lineItem/UsageType) allocated to the Amazon ECS task or Kubernetes pod compared to the overall CPU, memory, or accelerator resources available on the EC2 instance (referenced in the splitLineItem/ParentResourceId column). |
| `split_line_item_unused_cost` | `double` | yes | yes | **Table configuration:** Added by: INCLUDE SPLIT COST ALLOCATION DATA The unused cost for vCPU, memory, or accelerator resources (based on lineItem/UsageType) allocated for the time period to the Amazon ECS task or Kubernetes pod. Unused costs are costs associated with resources (CPU, memory, or accelerator resources) on the EC2 instance (referenced in the splitLineItem/ParentResourceId column) that were not utilized for the specified time period. This includes amortized costs if the EC2 instance (splitLineItem/parentResourceId) has upfront or partial upfront charges for reservations or Savings Plans. |
| `tags` | `mapmap<string, string>` | yes | yes | A map column containing key-value pairs of all tags and their values for a given line item. The values in this column are all of data type "string". Tag keys only appear in this column if they've been enabled as cost allocation tags in the Billing console. After being enabled, a particular key only appears in the map column if it has a value that applies to the specific line item. The keys of this column can be queried as individual columns using the dot operator. For more information, see Data query. |

</details>

## FOCUS v1.2 (AWS) — 60 columns

59 in scope, 1 present but not populated. File: `schemas/focus_v1_2_columns.json`.

| Group | In scope / total | Columns |
|---|---|---|
| `AWS` | 3 / 3 | `x_Discounts`, `x_Operation`, `x_ServiceCode` |
| `Dimension` | 44 / 45 | `AvailabilityZone`, `BillingAccountId`, `BillingAccountName`, `BillingAccountType`, `BillingCurrency`, `BillingPeriodEnd`, `BillingPeriodStart`, `CapacityReservationId`, `CapacityReservationStatus`, `ChargeCategory`, `ChargeClass`, `ChargeDescription`, `ChargeFrequency`, `ChargePeriodEnd`, `ChargePeriodStart`, `CommitmentDiscountCategory`, `CommitmentDiscountId`, `CommitmentDiscountName`, `CommitmentDiscountStatus`, `CommitmentDiscountType`, `CommitmentDiscountUnit`, `ConsumedUnit`, `InvoiceId`, `InvoiceIssuerName`, `PricingCategory`, `PricingCurrency`, `PricingUnit`, `ProviderName`, `PublisherName`, `RegionId`, `RegionName`, `ResourceId`, `ResourceName`, `ResourceType`, `ServiceCategory`, `ServiceName`, `ServiceSubcategory`, `SkuId`, `SkuMeter`, `SkuPriceDetails`, `SkuPriceId`, `SubAccountId`, `SubAccountName`, `SubAccountType`, `Tags` |
| `Metric` | 12 / 12 | `BilledCost`, `CommitmentDiscountQuantity`, `ConsumedQuantity`, `ContractedCost`, `ContractedUnitPrice`, `EffectiveCost`, `ListCost`, `ListUnitPrice`, `PricingCurrencyContractedUnitPrice`, `PricingCurrencyEffectiveCost`, `PricingCurrencyListUnitPrice`, `PricingQuantity` |

<details>
<summary>All columns, with type, nullability, requirement level, scope and description</summary>

| Column | Type | Nullable | Level | In scope | Description |
|---|---|---|---|---|---|
| `AvailabilityZone` | `string` | yes | Recommended | yes | A provider-assigned identifier for a physically separated and isolated area within a Region that provides high availability and fault tolerance. |
| `BilledCost` | `double` | no | Mandatory | yes | A charge serving as the basis for invoicing, inclusive of all reduced rates and discounts while excluding the amortization of upfront charges (one-time or recurring). |
| `BillingAccountId` | `string` | no | Mandatory | yes | The identifier assigned to a billing account by the provider. |
| `BillingAccountName` | `string` | yes | Mandatory | yes | The display name assigned to a billing account. |
| `BillingAccountType` | `string` | no | Conditional | yes | A provider-assigned name to identify the type of billing account. |
| `BillingCurrency` | `string` | no | Mandatory | yes | Represents the currency that a charge was billed in. |
| `BillingPeriodEnd` | `timestamp_milliseconds` | no | Mandatory | yes | The exclusive end bound of a billing period. |
| `BillingPeriodStart` | `timestamp_milliseconds` | no | Mandatory | yes | The inclusive start bound of a billing period. |
| `CapacityReservationId` | `string` | yes | Conditional | yes | The identifier assigned to a capacity reservation by the provider. |
| `CapacityReservationStatus` | `string` | yes | Conditional | yes | Indicates whether the charge represents either the consumption of a capacity reservation or when a capacity reservation is unused. |
| `ChargeCategory` | `string` | no | Mandatory | yes | Represents the highest-level classification of a charge based on the nature of how it is billed. |
| `ChargeClass` | `string` | yes | Mandatory | no | Indicates whether the row represents a correction to a previously invoiced billing period. |
| `ChargeDescription` | `string` | yes | Mandatory | yes | Self-contained summary of the charge's purpose and price. |
| `ChargeFrequency` | `string` | no | Recommended | yes | Indicates how often a charge will occur. |
| `ChargePeriodEnd` | `timestamp_milliseconds` | no | Mandatory | yes | The exclusive end bound of a charge period. |
| `ChargePeriodStart` | `timestamp_milliseconds` | no | Mandatory | yes | The inclusive start bound of a charge period. |
| `CommitmentDiscountCategory` | `string` | yes | Conditional | yes | Indicates whether the commitment discount identified in the CommitmentDiscountId column is based on usage quantity or cost (aka "spend"). |
| `CommitmentDiscountId` | `string` | yes | Conditional | yes | The identifier assigned to a commitment discount by the provider. |
| `CommitmentDiscountName` | `string` | yes | Conditional | yes | The display name assigned to a commitment discount. |
| `CommitmentDiscountQuantity` | `double` | yes | Conditional | yes | The amount of a commitment discount purchased or accounted for in commitment discount related rows that is denominated in Commitment Discount Units. |
| `CommitmentDiscountStatus` | `string` | yes | Conditional | yes | Indicates whether the charge corresponds with the consumption of a commitment discount or the unused portion of the committed amount. |
| `CommitmentDiscountType` | `string` | yes | Conditional | yes | A provider-assigned identifier for the type of commitment discount applied to the row. |
| `CommitmentDiscountUnit` | `string` | yes | Conditional | yes | The provider-specified measurement unit indicating how a provider measures the Commitment Discount Quantity of a commitment discount. |
| `ConsumedQuantity` | `double` | yes | Conditional | yes | The volume of a metered SKU associated with a resource or service used, based on the Consumed Unit. |
| `ConsumedUnit` | `string` | yes | Conditional | yes | Provider-specified measurement unit indicating how a provider measures usage of a metered SKU associated with a resource or service. |
| `ContractedCost` | `double` | no | Mandatory | yes | Cost calculated by multiplying contracted unit price and the corresponding Pricing Quantity. |
| `ContractedUnitPrice` | `double` | yes | Conditional | yes | The agreed-upon unit price for a single Pricing Unit of the associated SKU, inclusive of negotiated discounts, if present, while excluding negotiated commitment discounts or any other discounts. |
| `EffectiveCost` | `double` | no | Mandatory | yes | The amortized cost of the charge after applying all reduced rates, discounts, and the applicable portion of relevant, prepaid purchases (one-time or recurring) that covered this charge. |
| `InvoiceId` | `string` | yes | Recommended | yes | The provider-assigned identifier for an invoice encapsulating some or all charges in the corresponding billing period for a given billing account. |
| `InvoiceIssuerName` | `string` | no | Mandatory | yes | The name of the entity responsible for invoicing for the resources or services consumed. |
| `ListCost` | `double` | no | Mandatory | yes | Cost calculated by multiplying List Unit Price and the corresponding Pricing Quantity. |
| `ListUnitPrice` | `double` | yes | Conditional | yes | The suggested provider-published unit price for a single Pricing Unit of the associated SKU, exclusive of any discounts. |
| `PricingCategory` | `string` | yes | Conditional | yes | Describes the pricing model used for a charge at the time of use or purchase. |
| `PricingCurrency` | `string` | yes | Conditional | yes | The national or virtual currency denomination that a resource or service was priced in. |
| `PricingCurrencyContractedUnitPrice` | `double` | yes | Conditional | yes | The agreed-upon unit price for a single Pricing Unit of the associated SKU, inclusive of negotiated discounts, if present, while excluding negotiated commitment discounts or any other discounts, and expressed in Pricing Currency. |
| `PricingCurrencyEffectiveCost` | `double` | yes | Conditional | yes | The cost of the charge after applying all reduced rates, discounts, and the applicable portion of relevant, prepaid purchases (one-time or recurring) that covered this charge, as denominated in Pricing Currency. |
| `PricingCurrencyListUnitPrice` | `double` | yes | Conditional | yes | The suggested provider-published unit price for a single Pricing Unit of the associated SKU, exclusive of any discounts and expressed in Pricing Currency. |
| `PricingQuantity` | `double` | yes | Mandatory | yes | The volume of a given SKU associated with a resource or service used or purchased, based on the Pricing Unit. |
| `PricingUnit` | `string` | yes | Mandatory | yes | Provider-specified measurement unit for determining unit prices, indicating how the provider rates measured usage and purchase quantities after applying pricing rules like block pricing. |
| `ProviderName` | `string` | no | Mandatory | yes | The name of the entity that made the resources or services available for purchase. |
| `PublisherName` | `string` | no | Mandatory | yes | The name of the entity that produced the resources or services that were purchased. |
| `RegionId` | `string` | yes | Conditional | yes | Provider-assigned identifier for an isolated geographic area where a resource is provisioned or a service is provided. |
| `RegionName` | `string` | yes | Conditional | yes | The name of an isolated geographic area where a resource is provisioned or a service is provided. |
| `ResourceId` | `string` | yes | Conditional | yes | Identifier assigned to a resource by the provider. |
| `ResourceName` | `string` | yes | Conditional | yes | Display name assigned to a resource. |
| `ResourceType` | `string` | yes | Conditional | yes | The kind of resource the charge applies to. |
| `ServiceCategory` | `string` | no | Mandatory | yes | Highest-level classification of a service based on the core function of the service. |
| `ServiceName` | `string` | no | Mandatory | yes | An offering that can be purchased from a provider (e.g., cloud virtual machine, SaaS database, professional services from a systems integrator). |
| `ServiceSubcategory` | `string` | no | Recommended | yes | Secondary classification of the Service Category for a service based on its core function. |
| `SkuId` | `string` | yes | Conditional | yes | Provider-specified unique identifier that represents a specific SKU (e.g., a quantifiable good or service offering). |
| `SkuMeter` | `string` | yes | Conditional | yes | Describes the functionality being metered or measured by a particular SKU in a charge. |
| `SkuPriceId` | `string` | yes | Conditional | yes | A provider-specified unique identifier that represents a specific SKU Price associated with a resource or service used or purchased. |
| `SkuPriceDetails` | `map <string, string>` | yes | Conditional | yes | A set of properties of a SKU Price ID which are meaningful and common to all instances of that SKU Price ID. |
| `SubAccountId` | `string` | yes | Conditional | yes | An ID assigned to a grouping of resources or services, often used to manage access and/or cost. |
| `SubAccountName` | `string` | yes | Conditional | yes | A name assigned to a grouping of resources or services, often used to manage access and/or cost. |
| `SubAccountType` | `string` | yes | Conditional | yes | A provider-assigned name to identify the type of sub account. |
| `Tags` | `map <string, string>` | yes | Conditional | yes | The set of tags assigned to tag sources that account for potential provider-defined or user-defined tag evaluations. |
| `x_Discounts` | `map <string, double>` | yes | — | yes | A map column containing key-value pairs of any specific discounts that apply to this line item. |
| `x_Operation` | `string` | yes | — | yes | The specific AWS operation covered by this line item. This describes the specific usage of the line item. For example, a value of RunInstances indicates the operation of an Amazon EC2 instance. |
| `x_ServiceCode` | `string` | yes | — | yes | The code of the product measured. For example, Amazon EC2 is the product code for Amazon Elastic Compute Cloud. |

</details>

## FOCUS v1.4 — 65 columns

62 in scope, 3 present but not populated. File: `schemas/focus_v1_4_columns.json`.

| Group | In scope / total | Columns |
|---|---|---|
| `Dimension` | 49 / 51 | `AllocatedMethodId`, `AllocatedResourceId`, `AllocatedResourceName`, `AllocatedTags`, `AvailabilityZone`, `BillingAccountId`, `BillingAccountName`, `BillingAccountType`, `BillingCurrency`, `BillingPeriodEnd`, `BillingPeriodStart`, `CapacityReservationId`, `CapacityReservationStatus`, `ChargeCategory`, `ChargeClass`, `ChargeDescription`, `ChargeFrequency`, `ChargePeriodEnd`, `ChargePeriodStart`, `CommitmentDiscountCategory`, `CommitmentDiscountId`, `CommitmentDiscountName`, `CommitmentDiscountStatus`, `CommitmentDiscountType`, `CommitmentDiscountUnit`, `CommitmentProgramEligibilityDetails`, `ConsumedUnit`, `HostProviderName`, `InvoiceDetailId`, `InvoiceId`, `InvoiceIssuerName`, `PricingCategory`, `PricingCurrency`, `PricingUnit`, `RegionId`, `RegionName`, `ResourceId`, `ResourceName`, `ResourceType`, `ServiceCategory`, `ServiceName`, `ServiceProviderName`, `ServiceSubcategory`, `SkuId`, `SkuMeter`, `SkuPriceDetails`, `SkuPriceId`, `SubAccountId`, `SubAccountName`, `SubAccountType`, `Tags` |
| `Dimension / Metric` | 1 / 2 | `AllocatedMethodDetails`, `ContractApplied` |
| `Metric` | 12 / 12 | `BilledCost`, `CommitmentDiscountQuantity`, `ConsumedQuantity`, `ContractedCost`, `ContractedUnitPrice`, `EffectiveCost`, `ListCost`, `ListUnitPrice`, `PricingCurrencyContractedUnitPrice`, `PricingCurrencyEffectiveCost`, `PricingCurrencyListUnitPrice`, `PricingQuantity` |

<details>
<summary>All columns, with type, nullability, requirement level, scope and description</summary>

| Column | Type | Nullable | Level | In scope | Description |
|---|---|---|---|---|---|
| `AllocatedMethodDetails` | `JSON` | yes | Recommended | yes | A set of properties describing how resources are allocated in data generator-defined split cost allocation. |
| `AllocatedMethodId` | `String` | yes | Conditional | yes | A unique identifier defining the method of data generator-calculated split cost allocation. |
| `AllocatedResourceId` | `String` | yes | Conditional | yes | The identifier of the object to which cost is allocated in data generator-calculated split cost allocation. |
| `AllocatedResourceName` | `String` | yes | Conditional | yes | The display name of the object to which cost is allocated in data generator-calculated split cost allocation. |
| `AllocatedTags` | `JSON` | yes | Conditional | yes | A set of tags assigned to tag sources that are applicable to allocated charges in data generator-calculated split cost allocation. |
| `AvailabilityZone` | `String` | yes | Recommended | yes | A host-provider-assigned identifier for a physically separated and isolated area within a Region that provides high availability and fault tolerance. |
| `BilledCost` | `Decimal` | no | Mandatory | yes | Cost of a charge as invoiced by the invoice issuer in a given billing period. |
| `BillingAccountId` | `String` | no | Mandatory | yes | The identifier assigned to a billing account by the invoice issuer. |
| `BillingAccountName` | `String` | yes | Mandatory | yes | The display name assigned to a billing account. |
| `BillingAccountType` | `String` | no | Conditional | yes | An invoice-issuer-assigned name to identify the type of billing account. |
| `BillingCurrency` | `String` | no | Mandatory | yes | Represents the currency that a charge was billed in. |
| `BillingPeriodEnd` | `Date/Time` | no | Mandatory | yes | The exclusive end bound of a billing period. |
| `BillingPeriodStart` | `Date/Time` | no | Mandatory | yes | The inclusive start bound of a billing period. |
| `CapacityReservationId` | `String` | yes | Conditional | yes | The identifier assigned to a capacity reservation by the service provider. |
| `CapacityReservationStatus` | `String` | yes | Conditional | yes | Indicates whether the charge represents either the consumption of a capacity reservation or when a capacity reservation is unused. |
| `ChargeCategory` | `String` | no | Mandatory | yes | Represents the highest-level classification of a charge based on the nature of how it is billed. |
| `ChargeClass` | `String` | yes | Mandatory | no | Indicates whether a charge represents a correction to a previously closed billing period. |
| `ChargeDescription` | `String` | yes | Mandatory | yes | Self-contained summary of the charge's purpose and price. |
| `ChargeFrequency` | `String` | no | Recommended | yes | Indicates how often a charge will occur. |
| `ChargePeriodEnd` | `Date/Time` | no | Mandatory | yes | The exclusive end bound of a charge period. |
| `ChargePeriodStart` | `Date/Time` | no | Mandatory | yes | The inclusive start bound of a charge period. |
| `CommitmentDiscountCategory` | `String` | yes | Conditional | yes | Indicates whether the commitment discount identified in the CommitmentDiscountId column is based on usage quantity or cost (aka "spend"). |
| `CommitmentDiscountId` | `String` | yes | Conditional | yes | The identifier assigned to a commitment discount by the service provider. |
| `CommitmentDiscountName` | `String` | yes | Conditional | yes | The display name assigned to a commitment discount. |
| `CommitmentDiscountQuantity` | `Decimal` | yes | Conditional | yes | The amount of a commitment discount purchased or accounted for in commitment discount related rows that is denominated in Commitment Discount Units. |
| `CommitmentDiscountStatus` | `String` | yes | Conditional | yes | Indicates whether the charge corresponds with the consumption of a commitment discount or the unused portion of the committed amount. |
| `CommitmentDiscountType` | `String` | yes | Conditional | yes | A service-provider-assigned identifier for the type of commitment discount applied to the row. |
| `CommitmentDiscountUnit` | `String` | yes | Conditional | yes | The service-provider-specified measurement unit indicating how a service provider measures the Commitment Discount Quantity of a commitment discount. |
| `CommitmentProgramEligibilityDetails` | `JSON` | yes | Conditional | no | The types of commitment programs available for a specific usage row. |
| `ConsumedQuantity` | `Decimal` | yes | Conditional | yes | The volume of a metered SKU associated with a resource or service used, based on the Consumed Unit. |
| `ConsumedUnit` | `String` | yes | Conditional | yes | Service-provider-specified measurement unit indicating how a service provider measures usage of a metered SKU associated with a resource or service. |
| `ContractApplied` | `JSON` | yes | Conditional | no | A set of properties that associate a charge with one or more contract commitments. |
| `ContractedCost` | `Decimal` | no | Mandatory | yes | Cost calculated by multiplying contracted unit price and the corresponding Pricing Quantity. |
| `ContractedUnitPrice` | `Decimal` | yes | Conditional | yes | The agreed-upon unit price for a single Pricing Unit of the associated SKU, inclusive of negotiated discounts, if present, while excluding negotiated commitment discounts or any other discounts. |
| `EffectiveCost` | `Decimal` | no | Mandatory | yes | Cost of a charge based on the resources used, services used, or contract commitments recognized in a given charge period. |
| `HostProviderName` | `String` | yes | Mandatory | yes | The name of the entity whose resources are used by the Service Provider to make their resources or services available. |
| `InvoiceDetailId` | `String` | yes | Conditional | yes | The invoice-issuer-assigned identifier for an Invoice Detail record encapsulating charges in the corresponding billing period for a given billing account. |
| `InvoiceId` | `String` | yes | Conditional | yes | The invoice-issuer-assigned identifier for an invoice encapsulating charges in the corresponding billing period for a given billing account. |
| `InvoiceIssuerName` | `String` | no | Mandatory | yes | The name of the entity responsible for invoicing for the resources or services consumed. |
| `ListCost` | `Decimal` | no | Mandatory | yes | Cost calculated by multiplying List Unit Price and the corresponding Pricing Quantity. |
| `ListUnitPrice` | `Decimal` | yes | Conditional | yes | The suggested service-provider-published unit price for a single Pricing Unit of the associated SKU, exclusive of any discounts. |
| `PricingCategory` | `String` | yes | Conditional | yes | Describes the pricing model used for a charge at the time of use or purchase. |
| `PricingCurrency` | `String` | no | Conditional | yes | The national or virtual currency denomination that a resource or service was priced in. |
| `PricingCurrencyContractedUnitPrice` | `Decimal` | yes | Conditional | yes | The agreed-upon unit price for a single Pricing Unit of the associated SKU, inclusive of negotiated discounts, if present, while excluding negotiated commitment discounts or any other discounts, and expressed in Pricing Currency. |
| `PricingCurrencyEffectiveCost` | `Decimal` | no | Conditional | yes | The PricingCurrency-denominated equivalent of Effective Cost, representing the cost of a charge based on the resources used, services used, or contract commitments recognized in a given charge period. |
| `PricingCurrencyListUnitPrice` | `Decimal` | yes | Conditional | yes | The suggested service-provider-published unit price for a single Pricing Unit of the associated SKU, exclusive of any discounts and expressed in Pricing Currency. |
| `PricingQuantity` | `Decimal` | yes | Mandatory | yes | The volume of a given SKU associated with a resource or service used or purchased, based on the Pricing Unit. |
| `PricingUnit` | `String` | yes | Mandatory | yes | Service-provider-specified measurement unit for determining unit prices, indicating how the service provider rates measured usage and purchase quantities after applying pricing rules like block pricing. |
| `RegionId` | `String` | yes | Conditional | yes | Host-provider-assigned identifier for an isolated geographic area where a resource is provisioned or a service is provided. |
| `RegionName` | `String` | yes | Conditional | yes | The name of an isolated geographic area where a resource is provisioned or a service is provided. |
| `ResourceId` | `String` | yes | Conditional | yes | Identifier assigned to a resource by the service provider. |
| `ResourceName` | `String` | yes | Conditional | yes | Display name assigned to a resource. |
| `ResourceType` | `String` | yes | Conditional | yes | The kind of resource the charge applies to. |
| `ServiceCategory` | `String` | no | Mandatory | yes | Highest-level classification of a service based on the core function of the service. |
| `ServiceName` | `String` | no | Mandatory | yes | An offering that can be purchased from a service provider (e.g., cloud virtual machine, SaaS database, professional services from a systems integrator). |
| `ServiceProviderName` | `String` | no | Mandatory | yes | The name of the entity that made the resources or services available for purchase or consumption. |
| `ServiceSubcategory` | `String` | no | Recommended | yes | Secondary classification of the Service Category for a service based on its core function. |
| `SkuId` | `String` | yes | Conditional | yes | Service-provider-specified unique identifier that represents a specific SKU (e.g., a quantifiable good or service offering). |
| `SkuMeter` | `String` | yes | Conditional | yes | Describes the functionality being metered or measured by a particular SKU in a charge. |
| `SkuPriceDetails` | `JSON` | yes | Conditional | yes | A set of properties of a SKU Price ID which are meaningful and common to all instances of that SKU Price ID. |
| `SkuPriceId` | `String` | yes | Conditional | yes | A service-provider-specified unique identifier that represents a specific SKU Price associated with a resource or service used or purchased. |
| `SubAccountId` | `String` | yes | Conditional | yes | An ID assigned to a grouping of resources or services, often used to manage access and/or cost. |
| `SubAccountName` | `String` | yes | Conditional | yes | A name assigned to a grouping of resources or services, often used to manage access and/or cost. |
| `SubAccountType` | `String` | yes | Conditional | yes | A service-provider-assigned name to identify the type of sub account. |
| `Tags` | `JSON` | yes | Conditional | yes | The set of tags assigned to tag sources that account for potential provider-defined or user-defined tag evaluations. |

</details>

## FOCUS v1.5 — 69 columns

63 in scope, 6 present but not populated. File: `schemas/focus_v1_5_columns.json`.

| Group | In scope / total | Columns |
|---|---|---|
| `Dimension` | 50 / 55 | `AllocatedMethodId`, `AllocatedResourceId`, `AllocatedResourceName`, `AllocatedServiceName`, `AllocatedTags`, `AvailabilityZone`, `BillingAccountId`, `BillingAccountName`, `BillingAccountType`, `BillingCurrency`, `BillingPeriodEnd`, `BillingPeriodStart`, `CapacityReservationId`, `CapacityReservationStatus`, `ChargeCategory`, `ChargeClass`, `ChargeDescription`, `ChargeFrequency`, `ChargePeriodEnd`, `ChargePeriodStart`, `CommitmentDiscountCategory`, `CommitmentDiscountId`, `CommitmentDiscountName`, `CommitmentDiscountStatus`, `CommitmentDiscountType`, `CommitmentDiscountUnit`, `CommitmentProgramEligibilityDetails`, `ConsumedUnit`, `CredentialId`, `HostProviderName`, `InvoiceDetailId`, `InvoiceId`, `InvoiceIssuerName`, `PricingCategory`, `PricingCurrency`, `PricingUnit`, `PrincipalId`, `RegionId`, `RegionName`, `RequesterDetails`, `ResourceId`, `ResourceName`, `ResourceType`, `ServiceCategory`, `ServiceName`, `ServiceProviderName`, `ServiceSubcategory`, `SkuId`, `SkuMeter`, `SkuPriceDetails`, `SkuPriceId`, `SubAccountId`, `SubAccountName`, `SubAccountType`, `Tags` |
| `Dimension / Metric` | 1 / 2 | `AllocatedMethodDetails`, `ContractApplied` |
| `Metric` | 12 / 12 | `BilledCost`, `CommitmentDiscountQuantity`, `ConsumedQuantity`, `ContractedCost`, `ContractedUnitPrice`, `EffectiveCost`, `ListCost`, `ListUnitPrice`, `PricingCurrencyContractedUnitPrice`, `PricingCurrencyEffectiveCost`, `PricingCurrencyListUnitPrice`, `PricingQuantity` |

<details>
<summary>All columns, with type, nullability, requirement level, scope and description</summary>

| Column | Type | Nullable | Level | In scope | Description |
|---|---|---|---|---|---|
| `AllocatedMethodDetails` | `JSON` | yes | Recommended | yes | A set of properties describing how resources are allocated in data generator-defined split cost allocation. |
| `AllocatedMethodId` | `String` | yes | Conditional | yes | A unique identifier defining the method of data generator-calculated split cost allocation. |
| `AllocatedResourceId` | `String` | yes | Conditional | yes | The identifier of the object to which cost is allocated in data generator-calculated split cost allocation. |
| `AllocatedResourceName` | `String` | yes | Conditional | yes | The display name of the object to which cost is allocated in data generator-calculated split cost allocation. |
| `AllocatedServiceName` | `String` | yes | Conditional | yes | The display name of the service to which cost is allocated in data generator-calculated split cost allocation. |
| `AllocatedTags` | `JSON` | yes | Conditional | yes | A set of tags assigned to tag sources that are applicable to allocated charges in data generator-calculated split cost allocation. |
| `AvailabilityZone` | `String` | yes | Recommended | yes | A host-provider-assigned identifier for a physically separated and isolated area within a Region that provides high availability and fault tolerance. |
| `BilledCost` | `Decimal` | no | Mandatory | yes | Cost of a charge as invoiced by the invoice issuer in a given billing period. |
| `BillingAccountId` | `String` | no | Mandatory | yes | The identifier assigned to a billing account by the invoice issuer. |
| `BillingAccountName` | `String` | yes | Mandatory | yes | The display name assigned to a billing account. |
| `BillingAccountType` | `String` | no | Conditional | yes | An invoice-issuer-assigned name to identify the type of billing account. |
| `BillingCurrency` | `String` | no | Mandatory | yes | Represents the currency that a charge was billed in. |
| `BillingPeriodEnd` | `Date/Time` | no | Mandatory | yes | The exclusive end bound of a billing period. |
| `BillingPeriodStart` | `Date/Time` | no | Mandatory | yes | The inclusive start bound of a billing period. |
| `CapacityReservationId` | `String` | yes | Conditional | yes | The identifier assigned to a capacity reservation by the service provider. |
| `CapacityReservationStatus` | `String` | yes | Conditional | yes | Indicates whether the charge represents either the consumption of a capacity reservation or when a capacity reservation is unused. |
| `ChargeCategory` | `String` | no | Mandatory | yes | Represents the highest-level classification of a charge based on the nature of how it is billed. |
| `ChargeClass` | `String` | yes | Mandatory | no | Indicates whether a charge represents a correction to a previously closed billing period. |
| `ChargeDescription` | `String` | yes | Mandatory | yes | Self-contained summary of the charge's purpose and price. |
| `ChargeFrequency` | `String` | no | Recommended | yes | Indicates how often a charge will occur. |
| `ChargePeriodEnd` | `Date/Time` | no | Mandatory | yes | The exclusive end bound of a charge period. |
| `ChargePeriodStart` | `Date/Time` | no | Mandatory | yes | The inclusive start bound of a charge period. |
| `CommitmentDiscountCategory` | `String` | yes | Conditional | yes | Indicates whether the commitment discount identified in the CommitmentDiscountId column is based on usage quantity or cost (aka "spend"). |
| `CommitmentDiscountId` | `String` | yes | Conditional | yes | The identifier assigned to a commitment discount by the service provider. |
| `CommitmentDiscountName` | `String` | yes | Conditional | yes | The display name assigned to a commitment discount. |
| `CommitmentDiscountQuantity` | `Decimal` | yes | Conditional | yes | The amount of a commitment discount purchased or accounted for in commitment discount related rows that is denominated in Commitment Discount Units. |
| `CommitmentDiscountStatus` | `String` | yes | Conditional | yes | Indicates whether the charge corresponds with the consumption of a commitment discount or the unused portion of the committed amount. |
| `CommitmentDiscountType` | `String` | yes | Conditional | yes | A service-provider-assigned identifier for the type of commitment discount applied to the row. |
| `CommitmentDiscountUnit` | `String` | yes | Conditional | yes | The service-provider-specified measurement unit indicating how a service provider measures the Commitment Discount Quantity of a commitment discount. |
| `CommitmentProgramEligibilityDetails` | `JSON` | yes | Conditional | no | The types of commitment programs available for a specific usage row. |
| `ConsumedQuantity` | `Decimal` | yes | Conditional | yes | The volume of a metered SKU associated with a resource or service used, based on the Consumed Unit. |
| `ConsumedUnit` | `String` | yes | Conditional | yes | Service-provider-specified measurement unit indicating how a service provider measures usage of a metered SKU associated with a resource or service. |
| `ContractApplied` | `JSON` | yes | Conditional | no | A set of properties that associate a charge with one or more contract commitments. |
| `ContractedCost` | `Decimal` | no | Mandatory | yes | Cost calculated by multiplying contracted unit price and the corresponding Pricing Quantity. |
| `ContractedUnitPrice` | `Decimal` | yes | Conditional | yes | The agreed-upon unit price for a single Pricing Unit of the associated SKU, inclusive of negotiated discounts, if present, while excluding negotiated commitment discounts or any other discounts. |
| `CredentialId` | `String` | yes | Conditional | no | Identifier representing the credential presented on the request that produced a charge. |
| `EffectiveCost` | `Decimal` | no | Mandatory | yes | Cost of a charge based on the resources used, services used, or contract commitments recognized in a given charge period. |
| `HostProviderName` | `String` | yes | Mandatory | yes | The name of the entity whose resources are used by the Service Provider to make their resources or services available. |
| `InvoiceDetailId` | `String` | yes | Conditional | yes | The invoice-issuer-assigned identifier for an Invoice Detail record encapsulating charges in the corresponding billing period for a given billing account. |
| `InvoiceId` | `String` | yes | Conditional | yes | The invoice-issuer-assigned identifier for an invoice encapsulating charges in the corresponding billing period for a given billing account. |
| `InvoiceIssuerName` | `String` | no | Mandatory | yes | The name of the entity responsible for invoicing for the resources or services consumed. |
| `ListCost` | `Decimal` | no | Mandatory | yes | Cost calculated by multiplying List Unit Price and the corresponding Pricing Quantity. |
| `ListUnitPrice` | `Decimal` | yes | Conditional | yes | The suggested service-provider-published unit price for a single Pricing Unit of the associated SKU, exclusive of any discounts. |
| `PricingCategory` | `String` | yes | Conditional | yes | Describes the pricing model used for a charge at the time of use or purchase. |
| `PricingCurrency` | `String` | no | Conditional | yes | The national or virtual currency denomination that a resource or service was priced in. |
| `PricingCurrencyContractedUnitPrice` | `Decimal` | yes | Conditional | yes | The agreed-upon unit price for a single Pricing Unit of the associated SKU, inclusive of negotiated discounts, if present, while excluding negotiated commitment discounts or any other discounts, and expressed in Pricing Currency. |
| `PricingCurrencyEffectiveCost` | `Decimal` | no | Conditional | yes | The PricingCurrency-denominated equivalent of Effective Cost, representing the cost of a charge based on the resources used, services used, or contract commitments recognized in a given charge period. |
| `PricingCurrencyListUnitPrice` | `Decimal` | yes | Conditional | yes | The suggested service-provider-published unit price for a single Pricing Unit of the associated SKU, exclusive of any discounts and expressed in Pricing Currency. |
| `PricingQuantity` | `Decimal` | yes | Mandatory | yes | The volume of a given SKU associated with a resource or service used or purchased, based on the Pricing Unit. |
| `PricingUnit` | `String` | yes | Mandatory | yes | Service-provider-specified measurement unit for determining unit prices, indicating how the service provider rates measured usage and purchase quantities after applying pricing rules like block pricing. |
| `PrincipalId` | `String` | yes | Conditional | no | Identifier representing the principal to which access to a resource or service is granted. |
| `RegionId` | `String` | yes | Conditional | yes | Host-provider-assigned identifier for an isolated geographic area where a resource is provisioned or a service is provided. |
| `RegionName` | `String` | yes | Conditional | yes | The name of an isolated geographic area where a resource is provisioned or a service is provided. |
| `RequesterDetails` | `JSON` | yes | Conditional | no | A set of properties describing the requester associated with a charge. |
| `ResourceId` | `String` | yes | Conditional | yes | Identifier assigned to a resource by the service provider. |
| `ResourceName` | `String` | yes | Conditional | yes | Display name assigned to a resource. |
| `ResourceType` | `String` | yes | Conditional | yes | The kind of resource the charge applies to. |
| `ServiceCategory` | `String` | no | Mandatory | yes | Highest-level classification of a service based on the core function of the service. |
| `ServiceName` | `String` | no | Mandatory | yes | An offering that can be purchased from a service provider (e.g., cloud virtual machine, SaaS database, professional services from a systems integrator). |
| `ServiceProviderName` | `String` | no | Mandatory | yes | The name of the entity that made the resources or services available for purchase or consumption. |
| `ServiceSubcategory` | `String` | no | Recommended | yes | Secondary classification of the Service Category for a service based on its core function. |
| `SkuId` | `String` | yes | Conditional | yes | Service-provider-specified unique identifier that represents a specific SKU (e.g., a quantifiable good or service offering). |
| `SkuMeter` | `String` | yes | Conditional | yes | Describes the functionality being metered or measured by a particular SKU in a charge. |
| `SkuPriceDetails` | `JSON` | yes | Conditional | yes | A set of properties of a SKU Price ID which are meaningful and common to all instances of that SKU Price ID. |
| `SkuPriceId` | `String` | yes | Conditional | yes | A service-provider-specified unique identifier that represents a specific SKU Price associated with a resource or service used or purchased. |
| `SubAccountId` | `String` | yes | Conditional | yes | An ID assigned to a grouping of resources or services, often used to manage access and/or cost. |
| `SubAccountName` | `String` | yes | Conditional | yes | A name assigned to a grouping of resources or services, often used to manage access and/or cost. |
| `SubAccountType` | `String` | yes | Conditional | yes | A service-provider-assigned name to identify the type of sub account. |
| `Tags` | `JSON` | yes | Conditional | yes | The set of tags assigned to tag sources that account for potential provider-defined or user-defined tag evaluations. |

</details>
