-- Addendum A: nested teams, team memberships and optional event ownership by a team.
-- Composite keys keep every parent, membership and event assignment inside one organization.
CREATE TABLE teams (
    id text COLLATE "C" PRIMARY KEY,
    organization_id text COLLATE "C" NOT NULL REFERENCES organizations (id),
    parent_team_id text COLLATE "C",
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (organization_id, id),
    CHECK (parent_team_id IS NULL OR parent_team_id <> id),
    -- NO ACTION: a team with child teams cannot be deleted.
    FOREIGN KEY (organization_id, parent_team_id) REFERENCES teams (organization_id, id)
);

CREATE INDEX teams_organization_page ON teams (organization_id, created_at, id);
CREATE INDEX teams_parent_lookup ON teams (parent_team_id, id);

CREATE TABLE team_memberships (
    team_id text COLLATE "C" NOT NULL,
    organization_id text COLLATE "C" NOT NULL,
    user_id text COLLATE "C" NOT NULL,
    role text NOT NULL CHECK (role IN ('lead', 'member')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (team_id, user_id),
    -- Deleting a team removes its memberships.
    FOREIGN KEY (organization_id, team_id) REFERENCES teams (organization_id, id) ON DELETE CASCADE,
    -- Only organization members can join, and leaving the organization leaves every team.
    FOREIGN KEY (organization_id, user_id) REFERENCES memberships (organization_id, user_id) ON DELETE CASCADE
);

CREATE INDEX team_memberships_page ON team_memberships (team_id, created_at, user_id);
CREATE INDEX team_memberships_actor ON team_memberships (organization_id, user_id, team_id) INCLUDE (role);

-- Existing events keep a null team. NO ACTION: a team with events cannot be deleted.
ALTER TABLE events ADD COLUMN team_id text COLLATE "C";
ALTER TABLE events ADD FOREIGN KEY (organization_id, team_id) REFERENCES teams (organization_id, id);
CREATE INDEX events_team_lookup ON events (team_id, id) WHERE team_id IS NOT NULL;
