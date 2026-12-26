def migrate(cr, version):
    """Reserved and Deal shared one sequence: the pipeline showed Deal before Reserved."""
    for name, sequence in (('stage_reserved', 20), ('stage_done_deal', 40)):
        cr.execute("""
            UPDATE crm_stage SET sequence = %s
             WHERE sequence = 8 AND id = (
                   SELECT res_id FROM ir_model_data
                    WHERE module = 'real_estate_crm' AND model = 'crm.stage' AND name = %s)""", (sequence, name))
