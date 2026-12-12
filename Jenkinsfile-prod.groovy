pipeline {
    environment {
        ECR_REGISTRY      = "910556394401.dkr.ecr.ap-south-1.amazonaws.com"
        ECR_REPOSITORY    = "station-alerts"
        HELM_RELEASE_NAME = "station-alerts"
        HELM_CHART        = "oci://${ECR_REGISTRY}/helm-charts/batterysmart"
        EKS_CLUSTER_NAME  = "bs-analytics-eks-cluster"
        KUBE_CONTEXT      = "arn:aws:eks:ap-south-1:910556394401:cluster/${EKS_CLUSTER_NAME}"
        AWS_REGION        = "ap-south-1"
        DOCKERFILE_PATH   = "Dockerfile"
        HELM_TIMEOUT      = "60m0s"
    }

    parameters {
        choice(name: 'ENV_GROUP', choices: ['prod'], description: 'Environment to deploy the Pods')
        string(name: 'GIT_BRANCH', defaultValue: 'main', description: 'GitHub branch to deploy. This branch will be checked out.', trim: true)
        booleanParam(name: 'ONLY_ENV', defaultValue: false, description: 'Only update ConfigMap (config.yaml) and restart pods — no image build')
    }

    options {
        buildDiscarder(
            logRotator(
                artifactDaysToKeepStr: '',
                artifactNumToKeepStr: '',
                daysToKeepStr: '735',
                numToKeepStr: ''
            )
        )
        disableConcurrentBuilds()
        timestamps()
        ansiColor('xterm')
    }

    agent {
        label 'arm64'
    }

    stages {
        stage("AWS Login") {
            steps {
                script {
                    sh """
                        aws ecr get-login-password --region ${AWS_REGION} | docker login --username AWS --password-stdin ${ECR_REGISTRY}
                        aws ecr get-login-password --region ${AWS_REGION} | helm registry login --username AWS --password-stdin ${ECR_REGISTRY}
                        aws eks update-kubeconfig --name ${EKS_CLUSTER_NAME} --region ${AWS_REGION}
                    """
                }
            }
        }

        stage("Build & Push Image") {
            when {
                expression { return !params.ONLY_ENV }
            }
            steps {
                script {
                    sh """
                        docker buildx build \
                            --builder multi-node-builder \
                            --platform linux/amd64,linux/arm64 \
                            -f ${DOCKERFILE_PATH} \
                            -t ${ECR_REGISTRY}/${ECR_REPOSITORY}:${params.ENV_GROUP}-${BUILD_NUMBER} \
                            --push .
                    """
                }
            }
        }

        stage("Deploy") {
            steps {
                script {
                    if (!params.ONLY_ENV) {
                        sh """
                            helm upgrade ${HELM_RELEASE_NAME} ${HELM_CHART} \
                            --install \
                            --namespace analytics-${params.ENV_GROUP} \
                            --values helm/${params.ENV_GROUP}/values.yaml \
                            --values helm/${params.ENV_GROUP}/config.yaml \
                            --set image.tag=${params.ENV_GROUP}-${BUILD_NUMBER} \
                            --kube-context ${KUBE_CONTEXT} \
                            --create-namespace \
                            --cleanup-on-fail \
                            --take-ownership \
                            --wait \
                            --timeout ${HELM_TIMEOUT}
                        """
                    } else {
                        sh """
                            helm upgrade ${HELM_RELEASE_NAME} ${HELM_CHART} \
                            --install \
                            --namespace analytics-${params.ENV_GROUP} \
                            --reuse-values \
                            --values helm/${params.ENV_GROUP}/config.yaml \
                            --kube-context ${KUBE_CONTEXT} \
                            --create-namespace \
                            --cleanup-on-fail \
                            --take-ownership \
                            --wait \
                            --timeout ${HELM_TIMEOUT}
                        """
                    }
                }
            }
        }
    }
}
