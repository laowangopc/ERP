"""Candidate-local privacy; no ordinary evidence, cloud, or implicit HR transfer."""
from typing import Literal
from core.store import Conflict
from people_domain.private_materials import PrivateMaterials, PrivateUpload


class CandidatePrivateUpload(PrivateUpload):
    category: Literal['resume', 'interview', 'offer', 'contact']


class CandidatePrivateMaterials(PrivateMaterials):
    kind = 'candidate_private_material'
    access_kind = 'candidate_private_access'
    subject_key = 'candidate_id'
    subject_label = '候选人'
    api_prefix = '/api/people/candidate-private-materials'
    package_format = 'candidate-private-materials/1'
    package_title = '候选人私密材料'
    upload_model = CandidatePrivateUpload

    def __init__(self, service, auth):
        super().__init__(service, auth)
        # One limit and one bounded lease pool, not a second password-attempt budget.
        self.grants = service.private_materials.grants
        self.failures = service.private_materials.failures

    def owner(self, identifier, db=None):
        return self.service.recruitment.get(identifier, db)

    def check_upload_owner(self, row):
        if row['data'].get('status') not in {'applied', 'interviewing', 'offer_pending', 'accepted'}:
            raise Conflict('招聘已经结束或已交接入职，只能核对已有私密原件；新的人事材料请从员工资料入口保管。')
