package uk.gov.hmcts.opal.logging.messaging;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.tuple;

import jakarta.persistence.EntityManager;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.test.context.transaction.BeforeTransaction;
import org.springframework.transaction.annotation.Transactional;
import uk.gov.hmcts.opal.logging.domain.PdpoCategory;
import uk.gov.hmcts.opal.logging.generated.dto.AddPdpoLogRequest;
import uk.gov.hmcts.opal.logging.generated.dto.AddPdpoLogRequest.CategoryEnum;
import uk.gov.hmcts.opal.logging.generated.dto.ParticipantIdentifier;
import uk.gov.hmcts.opal.logging.persistence.entity.PdpoLogEntity;
import uk.gov.hmcts.opal.logging.persistence.entity.PdpoLogIndividualEntity;
import uk.gov.hmcts.opal.logging.persistence.repository.PdpoIdentifierRepository;
import uk.gov.hmcts.opal.logging.persistence.repository.PdpoLogRepository;
import uk.gov.hmcts.opal.logging.testsupport.AbstractIntegrationTest;

class PdpoQueueConsumerIntegrationTest extends AbstractIntegrationTest {

    @Autowired
    private PdpoQueueConsumer consumer;
    @Autowired
    private PdpoIdentifierRepository identifierRepository;
    @Autowired
    private PdpoLogRepository logRepository;
    @Autowired
    private EntityManager entityManager;

    // The consumer resolves business identifiers in a separate REQUIRES_NEW transaction.
    @BeforeTransaction
    void clean() {
        logRepository.deleteAll();
        identifierRepository.deleteAll();
    }

    @Test
    @Transactional
    void consumesLegacyMessageAndPersistsLog() throws Exception {
        AddPdpoLogRequest request = new AddPdpoLogRequest()
            .createdBy(new ParticipantIdentifier().id("queue-user").type("OPAL_USER_ID"))
            .businessIdentifier("QueueCo")
            .createdAt(OffsetDateTime.parse("2025-11-19T14:05:00Z"))
            .ipAddress("10.10.10.10")
            .category(CategoryEnum.COLLECTION)
            .individuals(List.of(new ParticipantIdentifier().id("person-1").type("DEFENDANT_ACCOUNT")));

        String payload = objectMapper.writeValueAsString(new PdpoQueueMessage("PDPO", queueDetails(request)));

        consumer.consume(payload);

        assertThat(identifierRepository.count()).isEqualTo(1);
        assertThat(logRepository.count()).isEqualTo(1);

        PdpoLogEntity persisted = logRepository.findAll().get(0);
        assertThat(persisted.getCreatedByIdentifier()).isEqualTo("queue-user");
        assertThat(persisted.getCreatedByIdentifierType()).isEqualTo("OPAL_USER_ID");
        assertThat(persisted.getBusinessIdentifier().getBusinessIdentifier()).isEqualTo("QueueCo");
        assertThat(persisted.getCategory()).isEqualTo(PdpoCategory.COLLECTION);
    }

    @Test
    @Transactional
    void consumesCompactMessageAndPersistsLog() throws Exception {
        consumer.consume(compactPayload(Map.of(
            "DEFENDANT_ACCOUNT", List.of("person-1", "person-2"),
            "PARENT_GUARDIAN", List.of("person-3"))));

        PdpoLogEntity persisted = logRepository.findAll().getFirst();
        assertThat(persisted.getBusinessIdentifier().getBusinessIdentifier()).isEqualTo("QueueCompact");
        assertThat(persisted.getIndividuals())
            .extracting(PdpoLogIndividualEntity::getIndividualType, PdpoLogIndividualEntity::getIndividualIdentifier)
            .containsExactlyInAnyOrder(
                tuple("DEFENDANT_ACCOUNT", "person-1"),
                tuple("DEFENDANT_ACCOUNT", "person-2"),
                tuple("PARENT_GUARDIAN", "person-3")
            );
    }

    @Test
    @Transactional
    void persistsDistinctRmParticipantTypesForOverlappingIds() {
        consumer.consume(compactPayload(Map.of(
            "RM_PARTY", List.of("42"),
            "RM_THIRD_PARTY_CONTACT", List.of("42"),
            "RM_DEBTOR_DETAIL", List.of("73"))));
        entityManager.flush();
        entityManager.clear();

        PdpoLogEntity persisted = logRepository.findAll().getFirst();
        assertThat(persisted.getIndividuals())
            .extracting(PdpoLogIndividualEntity::getIndividualType, PdpoLogIndividualEntity::getIndividualIdentifier)
            .containsExactlyInAnyOrder(
                tuple("RM_PARTY", "42"),
                tuple("RM_THIRD_PARTY_CONTACT", "42"),
                tuple("RM_DEBTOR_DETAIL", "73"));
    }

    private PdpoQueueDetails queueDetails(AddPdpoLogRequest request) {
        PdpoQueueDetails queueDetails = new PdpoQueueDetails();
        queueDetails.setCreatedBy(request.getCreatedBy());
        queueDetails.setBusinessIdentifier(request.getBusinessIdentifier());
        queueDetails.setCreatedAt(request.getCreatedAt());
        queueDetails.setIpAddress(request.getIpAddress());
        queueDetails.setCategory(request.getCategory());
        queueDetails.setRecipient(request.getRecipient());
        queueDetails.setIndividuals(objectMapper.valueToTree(request.getIndividuals()));
        return queueDetails;
    }

    private String compactPayload(Map<String, List<String>> individuals) {
        return objectMapper.writeValueAsString(Map.of(
            "log_type", "PDPO",
            "details", Map.of(
                "created_by", Map.of("id", "queue-user", "type", "OPAL_USER_ID"),
                "business_identifier", "QueueCompact",
                "created_at", "2025-11-19T14:05:00Z",
                "ip_address", "10.10.10.10",
                "category", "Collection",
                "individuals", individuals)));
    }
}
