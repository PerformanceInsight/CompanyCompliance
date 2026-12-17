"""Form widgets shared by the app's own screens."""
from django import forms


class ChipSelectMultiple(forms.SelectMultiple):
    """Pick several items from a list that can grow: the chosen ones show as tags with a × to remove them,
    and an "Add …" dropdown lists the others (see core/_chip_select_js.html). Without JavaScript it is a
    normal multiple-choice list."""

    def __init__(self, attrs=None, add_label="Add…"):
        super().__init__({"data-chip-select": add_label, **(attrs or {})})


class FilteredSelect(forms.Select):
    """A dropdown with small filter dropdowns above it (e.g. Type and Base Location), for long lists such as the
    resources on Assign Resource. filters: [(label, function(instance) -> value)]. The options carry their values
    as data attributes; core/_filtered_select_js.html narrows the list. Without JavaScript it is a normal list."""

    def __init__(self, filters, attrs=None):
        super().__init__({"data-filtered-select": "1", **(attrs or {})})
        self.filters = filters

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if instance is not None:
            for i, (_, get) in enumerate(self.filters):
                option["attrs"][f"data-f{i}"] = get(instance) or ""
        return option

    def render(self, name, value, attrs=None, renderer=None):
        from django.utils.html import format_html, format_html_join
        from django.utils.safestring import mark_safe

        values = [set() for _ in self.filters]
        for item in self.choices:
            instance = getattr(item[0], "instance", None)
            if instance is not None:
                for i, (_, get) in enumerate(self.filters):
                    values[i].add(get(instance) or "")
        boxes = []
        for i, (label, _) in enumerate(self.filters):
            opts = format_html_join("", '<option value="{}">{}</option>',
                                    ((v, v or "(None)") for v in sorted(values[i], key=lambda x: (x == "", x.lower()))))
            boxes.append(format_html('<label>{}<select data-filter-for="{}" data-filter="f{}"><option value="*">All'
                                     '</option>{}</select></label>', label, attrs.get("id") if attrs else name, i, opts))
        select = super().render(name, value, attrs, renderer)
        return format_html('<div class="filters filter-picker" style="margin-bottom:6px">{}</div>{}',
                           mark_safe("".join(boxes)), select)
