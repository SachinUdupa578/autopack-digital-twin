export interface ProductSpecs {
  material: string
  diameter_mm: number
  tolerance_mm: string
  finish: string
  refractive_index: string
  box_limit: number
}

export interface CatalogueProduct {
  id: string
  name: string
  title: string
  subtitle: string
  price_paise: number
  price_inr: number
  colour: string
  color_hex: string
  description: string
  image_url: string
  specs: ProductSpecs
  availability_status: 'AVAILABLE' | 'LIMITED' | 'UNAVAILABLE'
  is_available: boolean
  max_order_qty: number
}

export interface AvailabilityIssue {
  sku: string
  name: string
  requested: number
  reason: string
}

export interface AvailabilityCheckResult {
  available: boolean
  unavailable_products: AvailabilityIssue[]
  subtotal_paise: number
  subtotal_inr: number
  rush_surcharge_paise: number
  rush_surcharge_inr: number
  total_paise: number
  total_inr: number
  total_qty: number
  estimated_completion_seconds: number
  estimated_completion_at_ms: number
}

export interface CustomerOrder {
  order_id: string
  idempotency_key: string
  customer_id: string
  customer_status: 'Order Placed' | 'Accepted' | 'In Production' | 'Completed' | 'Cancelled' | string
  state: string
  order_type: 'standard' | 'rush' | string
  items: Record<string, number>
  total_qty: number
  base_price_paise: number
  surcharge_paise: number
  total_paise: number
  total_inr: number
  estimated_completion_at_ms?: number | null
  invoice_ref?: string | null
  can_cancel?: boolean
  created_at: number
  updated_at?: number
  completed_at?: number | null
}

export interface GuestCredentials {
  guest_display_id: string
  tracking_token: string
}

export interface CustomerNotification {
  notification_id: string
  customer_id: string
  order_id?: string | null
  type: string
  title: string
  message: string
  read: boolean
  created_at: number
}
