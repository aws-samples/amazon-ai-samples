# Example Corp: vendor invoice approval policy

> Synthetic sample document for the Amazon Ergo getting-started notebooks. It describes a fictional company.

Accounts payable checks every vendor invoice against these rules before payment. Invoices are listed in the order
they were received.

- **R1. Purchase order.** Every invoice must reference a purchase order number in the format `PO-` followed by five
  digits, for example `PO-10422`. An invoice with no PO number, or a PO number in another format, is **rejected**.
- **R2. Arithmetic.** The invoice total must equal the sum of quantity × unit price for every line item, plus tax,
  to the cent. If it doesn't, the invoice **needs review**.
- **R3. Approved vendors.** Only these vendors may be paid: Acme Cloud Services, Brightline Consulting and Northwind
  Office Supply. An invoice from any other vendor is **rejected**.
- **R4. Large invoices.** An invoice with a total above $10,000.00 must have `approved_by` set to a person whose role
  is Director or VP. Otherwise it **needs review**.
- **R5. Duplicates.** If two invoices have the same vendor and the same invoice number, the first one received is
  checked normally and every later one is **rejected** as a duplicate.

If no rule applies, the invoice is **approved**. If more than one rule applies, use the most severe decision:
rejected, then needs review, then approved. List every rule that applies.
