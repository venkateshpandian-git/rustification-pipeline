Feature: Quote Calculation Parity (Java -> Rust)
  As a pricing service consumer
  I want the migrated Rust service to compute exact quotes
  So that behavior matches the legacy Java service

  Scenario: Gold tier discount
    Given an amount of 100.00
    And customer tier "gold"
    When I calculate the quote
    Then the discount should be 15.00
    And the total should be 85.00

  Scenario: Silver tier discount
    Given an amount of 200.00
    And customer tier "silver"
    When I calculate the quote
    Then the discount should be 20.00
    And the total should be 180.00

  Scenario: Standard tier has no discount
    Given an amount of 50.00
    And customer tier "standard"
    When I calculate the quote
    Then the discount should be 0.00
    And the total should be 50.00
