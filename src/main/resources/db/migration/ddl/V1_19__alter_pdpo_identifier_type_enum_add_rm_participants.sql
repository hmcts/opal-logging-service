/**
* OPAL Program
*
* MODULE      : alter_pdpo_identifier_type_enum_add_rm_participants.sql
*
* DESCRIPTION : Add RM participant identifiers to t_pdpo_identifier_individual_type_enum
*
* VERSION HISTORY:
*
* Date          Author         Version     Nature of Change
* ----------    -----------    --------    ----------------------------------------------------------------------------
* 17/12/2026    Tom Reed       1.0         PO-11784, PO-11786, PO-11775, PO-11779 - RM Account Details participants
*
**/

ALTER TYPE t_pdpo_identifier_individual_type_enum
    ADD VALUE IF NOT EXISTS 'RM_PARTY';

ALTER TYPE t_pdpo_identifier_individual_type_enum
    ADD VALUE IF NOT EXISTS 'RM_THIRD_PARTY_CONTACT';

ALTER TYPE t_pdpo_identifier_individual_type_enum
    ADD VALUE IF NOT EXISTS 'RM_DEBTOR_DETAIL';
