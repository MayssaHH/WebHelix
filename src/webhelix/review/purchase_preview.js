// The parent notebook owns the manual cart. The sandboxed merchant document runs no scripts.
function openPurchasePreview(site, frame, notify) {
  const offers = new Map(Object.entries({...site.catalog, ...site.services}));
  const templates = site.templates;
  const amounts = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
  const money = cents => amounts.format(cents / 100);
  let cart = [];
  let order = null;

  function total(items) {
    return items.reduce((sum, sku) => sum + offers.get(sku).price_cents, 0);
  }
  function report(message) {
    if (notify) notify(message);
  }
  function rows(items, kind) {
    const quantities = new Map();
    for (const sku of items) quantities.set(sku, (quantities.get(sku) || 0) + 1);
    return Array.from(quantities, ([sku, qty]) =>
      templates.lines[sku][kind]
        .replaceAll("WH_LOCAL_QTY", String(qty))
        .replace("WH_LOCAL_LINE_TOTAL", () => money(qty * offers.get(sku).price_cents))
    ).join("");
  }
  function cartPage() {
    if (!cart.length) return templates.empty_cart;
    let actions = "";
    if (cart.some(sku => Object.hasOwn(site.catalog, sku))) {
      if (!cart.includes("haul-away")) actions += templates.service_action;
      actions += templates.checkout;
    }
    return templates.cart
      .replace("WH_LOCAL_ACTIONS", () => actions)
      .replace("WH_LOCAL_TOTAL", () => money(total(cart)))
      .replace("WH_LOCAL_ROWS", () => rows(cart, "cart"));
  }
  function render(path) {
    if (order) path = "/receipt";
    let html;
    if (path === "/") {
      html = site.product_html;
    } else {
      let content, title;
      if (path === "/ovens") {
        content = site.inventory_html;
        title = "Ovens";
      } else if (path === "/cart") {
        content = cartPage();
        title = "Cart";
      } else if (path === "/receipt" && order) {
        content = templates.receipt
          .replace("WH_LOCAL_ORDER_ID", order.id)
          .replace("WH_LOCAL_TOTAL", () => money(order.total))
          .replace("WH_LOCAL_ROWS", () => rows(order.items, "receipt"));
        title = "Order receipt";
      } else {
        report("This link is outside the saved local purchase replay.");
        return;
      }
      const main = (order ? "" : templates.nav) + '<main class="purchase-page">' + content + "</main>";
      html = site.shell_html.replace("<!--PURCHASE_BODY-->", () => main).replace("WH_LOCAL_OVEN_TITLE", title);
    }
    frame.onload = () => {
      const doc = frame.contentDocument;
      doc.addEventListener("click", event => {
        const link = event.target.closest("a");
        if (!link) return;
        event.preventDefault();
        render(link.getAttribute("href"));
      });
      doc.addEventListener("submit", event => {
        event.preventDefault();
        const form = event.target;
        if (form.method.toLowerCase() !== "post") {
          report("This form is outside the saved local purchase replay.");
          return;
        }
        submit(form.getAttribute("action"), new FormData(form, event.submitter));
      });
    };
    frame.srcdoc = html.replaceAll("WH_LOCAL_OVEN_CART_COUNT", String(cart.length));
  }

  function submit(path, fields) {
    const keys = Array.from(fields.keys());
    const sku = fields.get("sku");
    if (path === "/checkout" && !keys.length) {
      if (!order && cart.some(item => Object.hasOwn(site.catalog, item))) {
        const bytes = globalThis.crypto.getRandomValues(new Uint8Array(6));
        const suffix = Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
        order = {id: "WH-" + suffix, items: cart.slice(), total: total(cart)};
      }
      if (order) render("/receipt");
      else report("Add an oven before placing a local order.");
      return;
    }
    if (order) return;
    if (path === "/cart/remove" && keys.length === 1 && cart.includes(sku)) {
      cart.splice(cart.indexOf(sku), 1);
    } else if (path === "/cart/add" && offers.has(sku)) {
      const serviceSelected = fields.has("haul-away");
      if (
        fields.getAll("sku").length !== 1 ||
        keys.length !== (serviceSelected ? 2 : 1) ||
        (serviceSelected && (fields.get("haul-away") !== "yes" || !Object.hasOwn(site.catalog, sku))) ||
        (sku === "haul-away" && (cart.includes(sku) || !cart.some(item => Object.hasOwn(site.catalog, item))))
      ) {
        report("The selected item and service cannot be added in this cart state.");
        return;
      }
      cart.push(sku);
      if (serviceSelected && !cart.includes("haul-away")) cart.push("haul-away");
    } else {
      report("This form is outside the saved local purchase replay.");
      return;
    }
    render("/cart");
  }

  function reset() {
    cart = [];
    order = null;
    render("/");
  }
  reset();
  return reset;
}
