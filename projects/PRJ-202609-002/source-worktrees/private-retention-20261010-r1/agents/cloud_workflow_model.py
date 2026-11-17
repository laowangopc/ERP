"""Explicit SiliconFlow advice using the same bounded semantic validators.

No localhost masquerade: requests use the audited cloud gateway. The backend
holds the credential; request-level consent defaults off independently of
deployment scope. No method writes or approves business records.
"""
from agents.local_workflow_model import AdvisorUnavailable, LocalWorkflowModel
from production.model_gateway import ModelGateway, ModelGatewayError


class CloudWorkflowModel(LocalWorkflowModel):
    cloud = True

    def __init__(self, gateway: ModelGateway):
        if not isinstance(gateway, ModelGateway):
            raise ValueError('云端助手必须绑定已校验的统一模型网关。')
        self.gateway = gateway
        self.model_id = gateway.config.reasoning_model

    def _exchange(self, domain, payload, *, max_bytes=16*1024, allow_cloud=False):
        try:
            reply = self.gateway.chat(domain, payload, allow_cloud=allow_cloud, max_response_bytes=max_bytes)
        except ModelGatewayError:
            raise AdvisorUnavailable() from None
        return {'choices': [{'message': {'content': reply.content}}]}

    def answer_knowledge(self, query, results, *, allow_cloud=False):
        # Shared company knowledge is not reliably attributable to one role.
        # Do not relabel cross-role excerpts as finance to evade domain scope.
        if set(self.gateway.config.cloud_domains) != {'finance','legal','people','admin'}:
            raise AdvisorUnavailable()
        return super().answer_knowledge(query, results, allow_cloud=allow_cloud)

    @staticmethod
    def _result(selected, message):
        result = LocalWorkflowModel._result(selected, message)
        return {**result, 'mode': 'siliconflow-model-template-advice',
                'data_boundary': '仅在部署范围和本次请求均授权后向硅基流动发送问题与本职能模板元数据；调用计入统一台账和预算。不会保存业务字段或自动办理。'}
