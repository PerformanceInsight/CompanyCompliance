"""The level the screens show (top-bar switcher): chosen per session, else the person's own company, else the first
company. Used for rules, the impact matrix and (later) the manager view and compliance roll-up."""


def current_level(request):
    from core.views import LEVEL_SESSION_KEY
    from org.models import OrgNode, Person

    chosen = request.session.get(LEVEL_SESSION_KEY)
    if chosen:
        node = OrgNode.objects.filter(pk=chosen, active=True).first()
        if node:
            return node
    person = Person.for_user(request.user)
    if person and person.home_id and person.home.active:
        return person.home.company or person.home
    return OrgNode.companies().first()
