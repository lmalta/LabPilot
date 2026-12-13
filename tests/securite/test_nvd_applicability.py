from labpilot.securite.nvd_applicability import evaluer_applicabilite_nvd


CPE_CIBLE = "cpe:2.3:a:openbsd:openssh:*:*:*:*:*:*:*:*"
CPE_AUTRE = "cpe:2.3:a:apache:http_server:*:*:*:*:*:*:*:*"


def critere(cpe=CPE_CIBLE, vulnerable=True, **bornes):
    return {
        "vulnerable": vulnerable,
        "criteria": cpe,
        **bornes,
    }


def configuration(*criteres, operator="OR", negate=False):
    return [{
        "nodes": [{
            "operator": operator,
            "negate": negate,
            "cpeMatch": list(criteres),
        }]
    }]


def evaluer(version, configurations):
    return evaluer_applicabilite_nvd(
        cpe_cible=CPE_CIBLE,
        version_installee=version,
        configurations=configurations,
    )


def test_correspondance_cpe_et_version_exacte():
    resultat = evaluer("9.8", configuration(critere()))
    assert resultat["statut"] == "correspondance"


def test_non_correspondance_produit_different():
    resultat = evaluer("9.8", configuration(critere(cpe=CPE_AUTRE)))
    assert resultat["statut"] == "non_correspondance"


def test_version_dans_une_plage_inclusive():
    resultat = evaluer(
        "9.5",
        configuration(critere(
            versionStartIncluding="9.0",
            versionEndIncluding="9.8",
        )),
    )
    assert resultat["statut"] == "correspondance"


def test_version_egale_a_une_borne_exclusive():
    resultat = evaluer(
        "9.0",
        configuration(critere(
            versionStartExcluding="9.0",
            versionEndIncluding="10.0",
        )),
    )
    assert resultat["statut"] == "non_correspondance"


def test_version_au_dessus_d_une_borne_basse():
    resultat = evaluer(
        "9.5",
        configuration(critere(versionStartIncluding="9.0")),
    )
    assert resultat["statut"] == "correspondance"


def test_version_en_dessous_d_une_borne_haute():
    resultat = evaluer(
        "9.5",
        configuration(critere(versionEndExcluding="10.0")),
    )
    assert resultat["statut"] == "correspondance"


def test_version_non_comparable():
    resultat = evaluer(
        "version-inconnue",
        configuration(critere(versionStartIncluding="9.0")),
    )
    assert resultat["statut"] == "indeterminee"


def test_operateur_and():
    resultat = evaluer(
        "9.5",
        configuration(
            critere(versionStartIncluding="9.0"),
            critere(versionEndExcluding="10.0"),
            operator="AND",
        ),
    )
    assert resultat["statut"] == "correspondance"


def test_operateur_or():
    resultat = evaluer(
        "9.5",
        configuration(
            critere(cpe=CPE_AUTRE),
            critere(versionStartIncluding="9.0"),
            operator="OR",
        ),
    )
    assert resultat["statut"] == "correspondance"


def test_negation_du_noeud():
    resultat = evaluer(
        "9.5",
        configuration(critere(), negate=True),
    )
    assert resultat["statut"] == "non_correspondance"


def test_critere_environnemental_non_vulnerable():
    resultat = evaluer(
        "9.5",
        configuration(critere(vulnerable=False)),
    )
    assert resultat["statut"] == "indeterminee"


def test_configuration_mal_formee():
    resultat = evaluer(
        "9.5",
        [{"nodes": [{"operator": "XOR", "cpeMatch": []}]}],
    )
    assert resultat["statut"] == "indeterminee"


def test_configuration_avec_noeuds_imbriques():
    configurations = [{
        "nodes": [{
            "operator": "AND",
            "cpeMatch": [
                critere(versionStartIncluding="9.0"),
            ],
            "nodes": [{
                "operator": "OR",
                "cpeMatch": [
                    critere(cpe=CPE_AUTRE),
                    critere(versionEndExcluding="10.0"),
                ],
            }],
        }],
    }]

    # Les deux niveaux doivent correspondre.
    resultat = evaluer("9.5", configurations)
    assert resultat["statut"] == "correspondance"

    # Le premier niveau ne correspond plus : AND doit échouer.
    resultat = evaluer("8.5", configurations)
    assert resultat["statut"] == "non_correspondance"


def test_configuration_imbriquee_avec_contexte_inconnu():
    configurations = [{
        "nodes": [{
            "operator": "AND",
            "cpeMatch": [
                critere(versionStartIncluding="9.0"),
                critere(vulnerable=False),
            ],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "indeterminee"


def test_negation_au_niveau_configuration():
    configurations = [{
        "negate": True,
        "nodes": [{
            "operator": "OR",
            "cpeMatch": [critere()],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "non_correspondance"


def test_plusieurs_configurations_alternatives():
    configurations = [
        {"nodes": [{"operator": "OR", "cpeMatch": [critere(cpe=CPE_AUTRE)]}]},
        {"nodes": [{"operator": "OR", "cpeMatch": [critere()]}]},
    ]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "correspondance"


def test_analyser_cpe_accepte_un_separateur_echappe():
    from labpilot.securite.nvd_applicability import _analyser_cpe

    cpe = r"cpe:2.3:a:vendor:product\:edition:1.0:*:*:*:*:*:*:*"

    resultat = _analyser_cpe(cpe)

    assert resultat is not None
    assert resultat[4] == r"product\:edition"
    assert resultat[5] == "1.0"


def test_analyser_cpe_refuse_un_antislash_final():
    from labpilot.securite.nvd_applicability import _analyser_cpe

    cpe = "cpe:2.3:a:vendor:product:1.0:*:*:*:*:*:*:\\"

    assert _analyser_cpe(cpe) is None


def test_analyser_cpe_refuse_un_nombre_incorrect_de_composants():
    from labpilot.securite.nvd_applicability import _analyser_cpe

    cpe = "cpe:2.3:a:vendor:product:1.0:*:*"

    assert _analyser_cpe(cpe) is None


def test_cpe_joker_correspond_a_une_valeur_precise():
    from labpilot.securite.nvd_applicability import _correspondance_cpe

    cible = "cpe:2.3:a:vendor:product:1.0:*:*:*:*:*:*:*"
    critere = "cpe:2.3:a:vendor:product:*:*:*:*:*:*:*:*"

    assert _correspondance_cpe(cible, critere) is True


def test_cpe_non_applicable_ne_correspond_pas_a_une_valeur_precise():
    from labpilot.securite.nvd_applicability import _correspondance_cpe

    cible = "cpe:2.3:a:vendor:product:1.0:*:*:*:*:*:*:*"
    critere = "cpe:2.3:a:vendor:product:1.0:-:*:*:*:*:*:*"

    assert _correspondance_cpe(cible, critere) is False


def test_cpe_non_applicable_correspond_a_non_applicable():
    from labpilot.securite.nvd_applicability import _correspondance_cpe

    cible = "cpe:2.3:a:vendor:product:1.0:-:*:*:*:*:*:*"
    critere = "cpe:2.3:a:vendor:product:*:-:*:*:*:*:*:*"

    assert _correspondance_cpe(cible, critere) is True


def test_version_release_candidate_reste_indeterminee():
    resultat = evaluer(
        "9.8-rc1",
        configuration(critere(versionStartIncluding="9.0")),
    )
    assert resultat["statut"] == "indeterminee"


def test_version_ubuntu_reste_indeterminee():
    resultat = evaluer(
        "9.8ubuntu1",
        configuration(critere(versionStartIncluding="9.0")),
    )
    assert resultat["statut"] == "indeterminee"


def test_version_beta_reste_indeterminee():
    resultat = evaluer(
        "9.8~beta",
        configuration(critere(versionStartIncluding="9.0")),
    )
    assert resultat["statut"] == "indeterminee"


def test_versions_numeriques_a_composants_differents():
    resultat = evaluer(
        "9.8.2",
        configuration(critere(
            versionStartIncluding="9.8.1",
            versionEndIncluding="9.8.3",
        )),
    )
    assert resultat["statut"] == "correspondance"


def test_bornes_contradictoires_reste_indeterminee():
    resultat = evaluer(
        "9.5",
        configuration(critere(
            versionStartIncluding="10.0",
            versionEndIncluding="9.0",
        )),
    )
    assert resultat["statut"] == "indeterminee"


def test_bornes_identiques_avec_exclusion_reste_indeterminee():
    resultat = evaluer(
        "9.5",
        configuration(critere(
            versionStartExcluding="9.0",
            versionEndIncluding="9.0",
        )),
    )
    assert resultat["statut"] == "indeterminee"


def test_borne_de_version_vide_reste_indeterminee():
    resultat = evaluer(
        "9.5",
        configuration(critere(versionStartIncluding="")),
    )
    assert resultat["statut"] == "indeterminee"


def test_noeud_sans_operateur_reste_indetermine():
    configurations = [{
        "nodes": [{
            "negate": False,
            "cpeMatch": [critere()],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "indeterminee"


def test_noeud_sans_negate_utilise_false_par_defaut():
    configurations = [{
        "nodes": [{
            "operator": "OR",
            "cpeMatch": [critere()],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "correspondance"


def test_noeud_avec_cpe_match_invalide_reste_indetermine():
    configurations = [{
        "nodes": [{
            "operator": "OR",
            "negate": False,
            "cpeMatch": "invalide",
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "indeterminee"


def test_noeud_avec_nodes_invalides_reste_indetermine():
    configurations = [{
        "nodes": [{
            "operator": "OR",
            "negate": False,
            "cpeMatch": [critere()],
            "nodes": "invalide",
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "indeterminee"


def test_configuration_sans_operateur_utilise_or_par_defaut():
    configurations = [{
        "nodes": [{
            "operator": "OR",
            "negate": False,
            "cpeMatch": [critere()],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "correspondance"


def test_borne_de_version_none_reste_indeterminee():
    resultat = evaluer(
        "9.5",
        configuration(critere(versionStartIncluding=None)),
    )

    assert resultat["statut"] == "indeterminee"


def test_version_cpe_non_applicable_ne_correspond_pas():
    from labpilot.securite.nvd_applicability import evaluer_applicabilite_nvd

    cpe = "cpe:2.3:a:openbsd:openssh:-:*:*:*:*:*:*:*"
    configurations = [{
        "nodes": [{
            "operator": "OR",
            "cpeMatch": [critere(cpe=cpe)],
        }],
    }]

    resultat = evaluer("9.8", configurations)

    assert resultat["statut"] == "non_correspondance"


def test_version_cpe_joker_accepte_version_installee():
    resultat = evaluer(
        "9.8",
        configuration(critere()),
    )

    assert resultat["statut"] == "correspondance"


def test_noeud_vide_reste_indetermine():
    configurations = [{
        "nodes": [{
            "operator": "OR",
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "indeterminee"


def test_noeud_avec_branche_invalide_et_branche_valide():
    configurations = [{
        "nodes": [{
            "operator": "OR",
            "cpeMatch": [
                critere(),
                "critere-invalide",
            ],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "correspondance"


def test_noeud_and_avec_branche_invalide_et_branche_fausse():
    configurations = [{
        "nodes": [{
            "operator": "AND",
            "cpeMatch": [
                critere(cpe=CPE_AUTRE),
                "critere-invalide",
            ],
        }],
    }]

    resultat = evaluer("9.5", configurations)

    assert resultat["statut"] == "non_correspondance"


def test_cpe_crochets_litteraux_ne_sont_pas_des_motifs():
    from labpilot.securite.nvd_applicability import _correspondance_cpe

    cible = "cpe:2.3:a:vendor:product1:*:*:*:*:*:*:*:*"
    critere_cpe = "cpe:2.3:a:vendor:product[12]:*:*:*:*:*:*:*:*"

    assert _correspondance_cpe(cible, critere_cpe) is False


def test_version_absente_avec_cpe_version_joker():
    resultat = evaluer("", configuration(critere()))

    assert resultat["statut"] == "correspondance"


def test_version_absente_avec_cpe_version_exacte():
    cpe_exact = "cpe:2.3:a:openbsd:openssh:9.8:*:*:*:*:*:*:*"

    resultat = evaluer(
        "",
        configuration(critere(cpe=cpe_exact)),
    )

    assert resultat["statut"] == "indeterminee"


def test_version_absente_avec_borne_de_version():
    resultat = evaluer(
        "",
        configuration(critere(versionStartIncluding="9.0")),
    )

    assert resultat["statut"] == "indeterminee"


def test_noeud_avec_operateur_non_textuel_reste_indetermine():
    configurations = [{
        "nodes": [{
            "operator": [],
            "cpeMatch": [critere()],
        }],
    }]

    resultat = evaluer("9.8", configurations)

    assert resultat["statut"] == "indeterminee"


def test_configuration_avec_operateur_non_textuel_reste_indetermine():
    configurations = [{
        "operator": [],
        "nodes": [{
            "operator": "OR",
            "cpeMatch": [critere()],
        }],
    }]

    resultat = evaluer("9.8", configurations)

    assert resultat["statut"] == "indeterminee"