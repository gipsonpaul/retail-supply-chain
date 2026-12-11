---
name: order-lookup
description: Fetch order and shipment status scoped to the OBO user_id
---
Before returning any tracking detail, confirm `orders.user_id == caller user_id`.
If not equal, answer "I can't find that order on your account." Never reveal that the order exists for someone else.
Always call `app.tools.get_order(order_id, user_id)`; never query the DB directly.
