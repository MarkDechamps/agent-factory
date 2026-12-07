**SHOP-123**

**Implemented in shop-api PR #42 (merged).**
Orders now keep the delivery window the customer picked, and the confirmation mail shows it.

| # | Acceptance criterion | Status |
|---|---|---|
| 1 | The chosen delivery window is stored with the order | ✅ Covered |
| 2 | The confirmation mail shows the window | 🟡 Mail text covered |
| 3 | Orders without a window keep today's behaviour | ✅ Covered |

### 1. The chosen delivery window is stored with the order ✅
Placing an order stores the window from checkout; changing the address keeps it.
**Covered by:**
- **PlaceOrderUseCaseTest**:
  - should_store_delivery_window_from_checkout
  - should_keep_delivery_window_when_address_changes

### 2. The confirmation mail shows the window 🟡
The mail template renders the window; the real mail layout needs a manual look.
**Covered by:**
- **ConfirmationMailTest**: should_render_delivery_window

### 3. Orders without a window keep today's behaviour ✅
No window means no window line in the mail and no stored value.
**Covered by:**
- **PlaceOrderUseCaseTest**: should_place_order_without_delivery_window

**Not in this PR:** changing the window after the order is placed (SHOP-130).
