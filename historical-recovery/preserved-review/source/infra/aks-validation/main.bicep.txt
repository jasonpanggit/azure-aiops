targetScope = 'subscription'

@description('Region shared with the existing operations Log Analytics workspace.')
@minLength(1)
param location string

param resourceGroupName string = 'aiops-dev-aks-validation-rg'
param clusterName string = 'aiops-dev-validation-aks'
param nodeResourceGroupName string = 'aiops-dev-aks-validation-nodes-rg'

@description('Existing Log Analytics workspace; no workspace settings are changed.')
@minLength(1)
param workspaceResourceId string

@description('Supported GA Kubernetes patch selected during regional preflight.')
param kubernetesVersion string = '1.36.4'

var tags = {
  environment: 'dev'
  purpose: 'aiops-aks-validation'
  availability: 'single-node-non-ha'
}

resource validationGroup 'Microsoft.Resources/resourceGroups@2023-07-01' = {
  name: resourceGroupName
  location: location
  tags: tags
}

module validationCluster './cluster.bicep' = {
  name: 'aiops-aks-validation-cluster'
  scope: validationGroup
  params: {
    location: location
    clusterName: clusterName
    nodeResourceGroupName: nodeResourceGroupName
    workspaceResourceId: workspaceResourceId
    kubernetesVersion: kubernetesVersion
    tags: tags
  }
}

output clusterId string = validationCluster.outputs.clusterId
output resourceGroup string = validationGroup.name
output dataCollectionRuleId string = validationCluster.outputs.dataCollectionRuleId
