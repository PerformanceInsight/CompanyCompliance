"""Impact matrices: the default grid, and saving a change as a new version."""
from django.db import transaction

PROBABILITY = ["Rare", "Unlikely", "Possible", "Likely", "Almost certain", "Certain"]
IMPACT = ["Insignificant", "Minor", "Moderate", "Major", "Severe", "Catastrophic"]
BANDS = [{"name": "Low", "tone": "low"}, {"name": "Medium", "tone": "med"}, {"name": "High", "tone": "high"},
         {"name": "Extreme", "tone": "ext"}]
SIZES = [3, 4, 5, 6]
DEFAULT_SIZE = 5


def default_cells(size):
    """Bands by score (probability x impact) as a share of the largest score, as in the prototype."""
    top = size * size
    cells = {}
    for p in range(1, size + 1):
        for i in range(1, size + 1):
            share = p * i / top
            cells[f"{p},{i}"] = 3 if share >= .68 else 2 if share >= .4 else 1 if share >= .2 else 0
    return cells


def labels_for(size, defaults, current=None):
    """Step names for a size: keep names already given where there is one."""
    current = current or []
    return [current[i] if i < len(current) and current[i] else defaults[i] for i in range(size)]


def create_default(node, user=None):
    from org.models import ImpactMatrix

    return ImpactMatrix.objects.create(
        node=node, size=DEFAULT_SIZE, probability_labels=PROBABILITY[:DEFAULT_SIZE],
        impact_labels=IMPACT[:DEFAULT_SIZE], bands=BANDS, cells=default_cells(DEFAULT_SIZE), created_by=user)


@transaction.atomic
def save_version(node, size, probability_labels, impact_labels, cells, user=None):
    """A change to a level's matrix: the old version stays (inactive) so earlier ratings keep their meaning."""
    from org.models import ImpactMatrix

    if size not in SIZES:
        raise ValueError("The matrix is 3 × 3 to 6 × 6.")
    if len(probability_labels) != size or len(impact_labels) != size or any(
            not x.strip() for x in probability_labels + impact_labels):
        raise ValueError("Name every probability and impact step.")
    for p in range(1, size + 1):
        for i in range(1, size + 1):
            if cells.get(f"{p},{i}") not in range(len(BANDS)):
                raise ValueError("Every cell needs a band.")
    last = ImpactMatrix.objects.filter(node=node).order_by("-version").first()
    ImpactMatrix.objects.filter(node=node, active=True).update(active=False)
    return ImpactMatrix.objects.create(
        node=node, size=size, version=(last.version + 1 if last else 1),
        probability_labels=[x.strip() for x in probability_labels], impact_labels=[x.strip() for x in impact_labels],
        bands=BANDS, cells={k: cells[k] for k in cells if k.count(",") == 1}, created_by=user)


def remove_override(node):
    """A business unit goes back to its company's matrix (its own versions stay, inactive)."""
    from org.models import ImpactMatrix

    ImpactMatrix.objects.filter(node=node, active=True).update(active=False)
