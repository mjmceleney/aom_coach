"""How god powers are really used, in the player's words. Edit freely, and add a line whenever a review gets one wrong.

Keys are internal names, as lookup() shows them. Each entry has:
  note: one or two sentences, shown only when that god power comes up in a result.
  good_against (optional): 'armies', 'buildings' and/or 'villagers'. Replaces what powers.category works out from the
    game data, so leaving out 'armies' also stops the god power counting as missed during attacks on the team.
  not_during_attacks (optional): True stops the god power counting as missed during attacks, whatever its category.
"""

GOD_POWER_NOTES = {
    'AsgardianBastion': {
        'not_during_attacks': True,
        'note': 'A slow-building hill fort that costs no other resources and comes early. It builds itself, so it works '
                'where you have no infantry to build with. Not useful in the middle of an attack: use it to set up a '
                'defensive position for later, bolster a forward base, or get access to the units it can build.',
    },
    'Fimbulwinter': {
        'note': 'Good whenever you can cast it, but best while the armies are fighting: players are busy and have less '
                'at their base to defend with.',
    },
    'ForestFire': {
        'good_against': ['villagers', 'buildings'],
        'note': 'Best on villagers chopping trees or near buildings. Armies walk out of it, and it is dangerous near '
                'your own base. Orders do not show villagers, so a cast with no buildings in range may still have hit some.',
    },
    'Frost': {
        'note': 'Frozen units take hugely reduced damage and are nearly impossible to kill, so do not attack them. '
                'Use it to buy time to train units or get help, or to damage the enemy base while their army is frozen.',
    },
    'Gullinbursti': {
        'note': 'Summons a boar that attacks units and buildings, stronger than almost any unit but a titan. It can only '
                'be summoned near town centers your team controls and lasts a limited time, so it is usually defensive.',
    },
    'Inferno': {
        'good_against': ['armies', 'buildings'],
        'note': 'Easiest on static targets like buildings. Very strong against stationary armies and usable on an army '
                'in a pinch, but hard to aim at anything that might move. On top of Pestilence it wastes some of that god '
                'power by destroying the buildings, so cast it as Pestilence ends, or on a separate spot close by.',
    },
    'Pestilence': {
        'note': 'Great on pushes: enemy buildings produce units far more slowly and most defensive buildings cannot attack.',
    },
    'Sentinel': {
        'note': 'Defensive: early on when defending, or against raids later. It loses a lot of effectiveness later in the '
                'game, as the sentinels are weak targets.',
    },
    'Tempest': {
        'note': 'Slows and damages an army, so it is good during a push or in defense. Probably a little better in defense, '
                'as it leaves enemies vulnerable to defensive buildings.',
    },
    'TitanGate': {
        'note': 'Places the foundation that eventually produces a titan. Building it takes a good bit of time.',
    },
    'UnderworldPassage': {
        'note': 'Best used to attack behind an enemy base, or placed near two fronts so your army can move between them, '
                'preferably the first. A Pegasus can usually scout a good place for it.',
    },
    # --- Greek ---
    'Bolt': {
        'note': 'Kills or heavily damages a single high-value target; save for an expensive myth unit, hero, or key early unit.',
    },
    'Bronze': {
        'note': 'Cuts hack and pierce damage taken by your army in an area; cast right as a major fight engages.',
    },
    'CeaseFire': {
        'not_during_attacks': True,
        'note': 'Halts all fighting temporarily; use to survive an unfavorable push, finish an age-up/TC, or reposition.',
    },
    'Curse': {
        'good_against': ['armies'],
        'note': 'Turns enemy human soldiers into pigs; cast on a clumped enemy army during a fight to swing numbers fast.',
    },
    'Earthquake': {
        'good_against': ['buildings'],
        'note': 'Destroys buildings and damages nearby units; best on a crowded enemy base or production cluster.',
    },
    'LightningStorm': {
        'good_against': ['armies'],
        'note': 'Deals heavy area damage to enemy armies; cast on a large clumped army once engaged so it cannot easily walk out.',
    },
    'Lure': {
        'not_during_attacks': True,
        'note': 'Draws huntable animals to a safe spot near your base; cast early to secure safe, fast food income.',
    },
    'PlentyVault': {
        'not_during_attacks': True,
        'note': 'Generates a steady stream of all resources; cast as soon as it is available in a safe spot near your base.',
    },
    'Restoration': {
        'note': 'Rapidly heals friendly units in an area; cast mid-fight when your frontline is taking heavy damage.',
    },
    'Spy': {
        'not_during_attacks': True,
        'note': 'Grants permanent line of sight on an enemy unit; use on a mobile unit or villager to track enemy plans.',
    },
    # --- Egyptian ---
    'Ancestors': {
        'good_against': ['armies'],
        'note': 'Summons temporary minions to fight; cast right when an engagement starts so they soak damage and deal DPS.',
    },
    'Citadel': {
        'not_during_attacks': True,
        'note': 'Upgrades a town center into a Citadel with stronger defense and population; cast on a key forward or main TC.',
    },
    'Eclipse': {
        'not_during_attacks': True,
        'note': 'Blocks other god powers and buffs myth units; pair with a myth-unit push or right before Ancestors/Locusts.',
    },
    'LocustSwarm': {
        'good_against': ['villagers', 'armies'],
        'note': 'Sweeps across enemy farms and villagers; aim across active gatherers or a packed enemy army.',
    },
    'Meteor': {
        'good_against': ['buildings', 'armies'],
        'note': 'Smashes buildings and units in a large area; aim at a dense enemy base or town center cluster.',
    },
    'PlagueOfSerpents': {
        'note': 'Spawns snakes that fight land or water units; useful early for raiding, defending, or contesting water.',
    },
    'Prosperity': {
        'not_during_attacks': True,
        'note': 'Boosts gold gathering; cast when many villagers are actively mining gold.',
    },
    'Rain': {
        'not_during_attacks': True,
        'note': 'Greatly speeds up farm gathering for everyone (more for you); cast once you have a solid farm economy.',
    },
    'ShiftingSands': {
        'not_during_attacks': True,
        'note': 'Teleports units in an area; use to raid an exposed economy, rescue a trapped army, or ambush.',
    },
    'SonOfOsiris': {
        'note': 'Transforms your Pharaoh into a powerful ranged hero; keep it protected behind your army so it is not sniped.',
    },
    'Tornado': {
        'good_against': ['buildings', 'armies'],
        'note': 'Tears through buildings and scatters/damages units; cast into an enemy base or clumped army.',
    },
    'Vision': {
        'not_during_attacks': True,
        'note': 'Reveals a large area temporarily; use to scout enemy expansions, armies, or target an offensive god power.',
    },
    # --- Norse ---
    'DwarvenMine': {
        'not_during_attacks': True,
        'note': 'Creates a rich gold mine; cast early for safe gold or late when map gold is running low.',
    },
    'FlamingWeapons': {
        'note': 'Boosts unit attack damage for a short duration; cast just as your army commits to a decisive fight.',
    },
    'GreatHunt': {
        'not_during_attacks': True,
        'note': 'Multiplies a herd or hunt pack; cast early on the largest nearby huntable group for maximum food.',
    },
    'HealingSpring': {
        'not_during_attacks': True,
        'note': 'Creates a permanent healing spot (that can be captured); place near your main rally or defensive line.',
    },
    'Nidhogg': {
        'note': 'Summons a strong flying dragon; use to pressure bases or fights, while keeping it away from massed archers/heroes.',
    },
    'Ragnarok': {
        'note': 'Converts all gatherers into Heroes of Ragnarok; only cast when you have enough banked resources or a decisive push.',
    },
    'Undermine': {
        'good_against': ['buildings'],
        'note': 'Damages buildings and walls along a line; use to breach walls or weaken fortresses and town centers during a push.',
    },
    'WalkingWoods': {
        'good_against': ['armies', 'buildings'],
        'note': 'Animates trees into fighters; cast near an enemy woodline to disrupt villagers or next to a fight/base.',
    },
    # --- Atlantean ---
    'Carnivora': {
        'good_against': ['armies'],
        'note': 'Summons a stationary plant that devours nearby units; place on a choke, woodline, or right on an enemy push.',
    },
    'Chaos': {
        'good_against': ['armies'],
        'note': 'Turns enemy units hostile to each other; cast on high-value or dense enemy units in the middle of a fight.',
    },
    'Deconstruction': {
        'good_against': ['buildings'],
        'note': 'Dismantles an enemy building; use on an expensive fortress, wonder, or key production building.',
    },
    'GaiaForest': {
        'not_during_attacks': True,
        'note': 'Spawns Lush-covered trees; place near your base for safe wood and Lush regeneration/blocking.',
    },
    'HesperidesTree': {
        'not_during_attacks': True,
        'note': 'Creates a tree that trains Dryads and blocks other god powers nearby; place safely in your base.',
    },
    'Implode': {
        'good_against': ['armies', 'buildings'],
        'note': 'Pulls in and blasts enemy units and buildings; cast into a large enemy army or base cluster.',
    },
    'Shockwave': {
        'good_against': ['armies'],
        'note': 'Knocks back and stuns enemy units; cast during a fight to disrupt enemy formations or catch retreating units.',
    },
    'SpiderLair': {
        'good_against': ['villagers', 'armies'],
        'note': 'Places hidden traps that kill enemy units; place on enemy gold mines, hunt, or likely raid paths.',
    },
    'TartarianGate': {
        'good_against': ['buildings', 'armies'],
        'note': 'Opens a gate spawning Tartarian Spawn in the enemy base; place behind their base or on key production.',
    },
    'Traitor': {
        'note': 'Converts a single enemy unit to your side; target an expensive myth unit or siege weapon.',
    },
    'Valor': {
        'not_during_attacks': True,
        'note': 'Promotes units to heroes; use on citizens early for faster gathering or on soldiers against myth units.',
    },
    'Vortex': {
        'not_during_attacks': True,
        'note': 'Teleports your army across the map; use to ambush an undefended base or rush home to defend.',
    },
    # --- Chinese ---
    'BlazingPrairie': {
        'good_against': ['armies', 'villagers'],
        'note': 'Burns an area over time; cast on stationary targets, villagers, or to zone a choke during a fight.',
    },
    'Creation': {
        'not_during_attacks': True,
        'note': 'Boosts early economy/spawns; cast promptly when available to accelerate your opening.',
    },
    'DragonTyphoon': {
        'good_against': ['armies', 'buildings'],
        'note': 'Sweeps through enemy armies and buildings; aim at a dense fight or base.',
    },
    'DroughtLand': {
        'good_against': ['buildings', 'armies'],
        'note': 'Weakens enemy area and buildings; cast over an enemy base or defensive line during a push.',
    },
    'EarthWall': {
        'not_during_attacks': True,
        'note': 'Raises instant earthen walls; use to seal off raids, trap units, or protect an exposed resource.',
    },
    'ForestProtection': {
        'not_during_attacks': True,
        'note': 'Shields and fortifies a position; cast near an exposed base or forward push.',
    },
    'GreatFlood': {
        'good_against': ['armies', 'buildings'],
        'note': 'Sends a wave damaging and knocking back enemies along a line; aim through a clumped army or base.',
    },
    'ProsperousSeeds': {
        'not_during_attacks': True,
        'note': 'Accelerates resource generation; cast early in a safe economic hub.',
    },
    'Swampland': {
        'good_against': ['armies'],
        'note': 'Slows enemies in an area; cast on an enemy army during a fight or retreat.',
    },
    'ThePeachBlossomSpring': {
        'not_during_attacks': True,
        'note': 'Generates steady resources over time; place safely behind your base as early as possible.',
    },
    'Vanish': {
        'not_during_attacks': True,
        'note': 'Cloaks your units temporarily; use to sneak a raid past defenses or disengage.',
    },
    'VibrantLand': {
        'not_during_attacks': True,
        'note': 'Enriches land around your base for stronger economy; cast early where your villagers work.',
    },
    'YinglongsWrath': {
        'good_against': ['armies', 'buildings'],
        'note': 'Unleashes heavy area damage; cast on a major engagement or enemy base.',
    },
    # --- Japanese ---
    'AmeNoUkihashi': {
        'not_during_attacks': True,
        'note': 'Creates a bridge/transport link; use to bypass chokes or flank an enemy base.',
    },
    'DivineSlash': {
        'good_against': ['armies'],
        'note': 'Deals burst area damage along a strike; aim at clustered enemy units during a fight.',
    },
    'Goshinboku': {
        'not_during_attacks': True,
        'note': 'Places a sacred tree buffing nearby economy/units; place near your main base or shrines.',
    },
    'HachimansBlessing': {
        'note': 'Buffs combat strength of nearby friendly units; cast right as a major fight starts.',
    },
    'Kusanagi': {
        'good_against': ['armies'],
        'note': 'Delivers a sweeping combat strike; cast on engaged enemy troops.',
    },
    'NewMoon': {
        'not_during_attacks': True,
        'note': 'Boosts research/production or economy timing; cast early when queued up.',
    },
    'SacredGate': {
        'not_during_attacks': True,
        'note': 'Sets up a sacred gate for mobility/reinforcement; place to connect your base to a front.',
    },
    'Shogun': {
        'note': 'Summons or empowers a strong commander unit; keep it supported by your main army.',
    },
    'ShrineOfTheHunt': {
        'not_during_attacks': True,
        'note': 'Creates a shrine/hunt boost; place early near resources to boost favor and food.',
    },
    'SolarShield': {
        'note': 'Protects friendly units in a fight; cast when enemy burst or ranged fire focuses your frontline.',
    },
    'Tailwind': {
        'not_during_attacks': True,
        'note': 'Speeds up units/ships; use to catch armies, raid, or win water rotations.',
    },
    'ThunderBurst': {
        'good_against': ['armies'],
        'note': 'Strikes an area with lightning; cast on a clumped enemy army.',
    },
    'TreeCherryGrow': {
        'not_during_attacks': True,
        'note': 'Grows cherry trees for safe wood/economy; cast near your base.',
    },
    # --- Aztec ---
    'AgaveBloom': {
        'not_during_attacks': True,
        'note': 'Spawns agave resources near your base; cast early to bolster economy.',
    },
    'AnimalSacrifice': {
        'not_during_attacks': True,
        'note': 'Converts animals into favor/bonuses; use when you have safe herdables.',
    },
    'BloodPact': {
        'note': 'Empowers your army at a cost; cast right before committing to a decisive engagement.',
    },
    'CommunalHearth': {
        'not_during_attacks': True,
        'note': 'Boosts base economy/villager output; cast early near your main town center.',
    },
    'CorruptedGround': {
        'good_against': ['armies'],
        'note': 'Creates hazardous ground that hurts/weakens enemies; place on a choke or active fight.',
    },
    'MonolithOfTlaloc': {
        'note': 'Places a defensive/area monolith; use to anchor a forward position or defend a base.',
    },
    'ObsidianMirror': {
        'not_during_attacks': True,
        'note': 'Provides vision/utility; use to scout enemy movements or set up a push.',
    },
    'SmitingGust': {
        'good_against': ['armies'],
        'note': 'Pushes and damages enemy units; cast during a fight to disrupt formation.',
    },
    'Starfall': {
        'good_against': ['armies', 'buildings'],
        'note': 'Rains stars over an area; cast on a clumped enemy army or base.',
    },
    'UnderworldInvasion': {
        'good_against': ['armies', 'buildings'],
        'note': 'Summons invaders into the target area; cast behind an enemy base or onto an active fight.',
    },
    'VenomBeast': {
        'note': 'Summons a venom myth unit; use to raid or support a push.',
    },
    'Volcano': {
        'good_against': ['buildings', 'armies'],
        'note': 'Erupts and batters a wide area; cast on a dense enemy base or defensive cluster.',
    },
    'Wither': {
        'good_against': ['armies'],
        'note': 'Weakens enemy units in an area; cast as a major fight begins.',
    },
    # --- Shared / Other ---
    'WalkingBerryBushes': {
        'not_during_attacks': True,
        'note': 'Creates movable berry bushes; cast early and move them right next to a town center or granary.',
    },
}
