-- Lean 4 invariant model for critical pure pricing logic
namespace QuoteInvariants

def discountRate (tier : String) : Float :=
  if tier == "gold" then 0.15
  else if tier == "silver" then 0.10
  else 0.0

-- Specification property: discount never exceeds input amount for non-negative values
theorem discount_bounded_nonneg (amount rate : Nat) (h : rate <= 100) :
    (amount * rate) / 100 <= amount := by
  exact Nat.div_le_of_le_mul (by
    calc
      amount * rate <= amount * 100 := Nat.mul_le_mul_left amount h
      _ = 100 * amount := Nat.mul_comm amount 100)

end QuoteInvariants
